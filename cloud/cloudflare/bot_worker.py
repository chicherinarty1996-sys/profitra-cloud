"""Cloudflare Worker: Telegram webhook + read-only state API.

No trading logic here. The Worker answers owner commands from the latest
snapshot in D1 and queues control commands for the scheduled GitHub Actions run.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import urlparse

from workers import Response, WorkerEntrypoint, fetch

from formatting import handle_command

PENDING_TTL_SECONDS = 900


def _allowed(user_id: object, raw_list: str) -> bool:
    try:
        uid = int(user_id)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    allowed = {int(x) for x in raw_list.split(",") if x.strip().lstrip("-").isdigit()}
    return uid in allowed


async def _send(token: str, chat_id: object, text: str) -> None:
    await fetch(
        f"https://api.telegram.org/bot{token}/sendMessage",
        method="POST",
        headers={"content-type": "application/json"},
        body=json.dumps({"chat_id": chat_id, "text": text[:3500]}),
    )


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        path = urlparse(str(request.url)).path

        if request.method == "OPTIONS":
            return Response("", headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Headers": "content-type, authorization, x-profitra-token",
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            })

        if path.startswith("/telegram/"):
            return await self._telegram(request, path.rsplit("/", 1)[-1])

        if path.startswith("/api/"):
            return await self._api(request, path[5:])

        return Response("PROFITRA worker. Use /telegram/<secret> or /api/<endpoint>.", status=200)

    async def _telegram(self, request, secret: str):
        if secret != getattr(self.env, "WEBHOOK_SECRET", ""):
            return Response("Unauthorized", status=401)
        try:
            update = json.loads(await request.text())
        except Exception:
            return Response("Bad request", status=400)

        message = update.get("message") or {}
        text = str(message.get("text") or "")
        user = message.get("from") or {}
        user_id = user.get("id")
        allowed = _allowed(user_id, getattr(self.env, "ALLOWED_USER_IDS", ""))
        reply, command = handle_command(text, await self._state(), allowed=allowed)

        if command:
            await self.env.DB.prepare(
                "INSERT INTO commands (command, args, status, created_at) VALUES (?, ?, 'PENDING', ?)"
            ).bind(command, "", datetime.now(timezone.utc).isoformat()).run()
        if message.get("chat", {}).get("id") is not None:
            await _send(getattr(self.env, "TELEGRAM_BOT_TOKEN", ""), message["chat"]["id"], reply)
        return Response.json({"ok": True})

    async def _api(self, request, key: str):
        expected = getattr(self.env, "READ_TOKEN", "")
        supplied = request.headers.get("x-profitra-token", "")
        if not expected or supplied != expected:
            return Response("Unauthorized", status=401)
        payload = await self._state()
        if key == "health":
            return Response.json({
                "healthy": True,
                "status": ((payload.get("system/status") or {}).get("system") or {}).get("status", "UNKNOWN"),
                "components": [],
            }, headers={"Access-Control-Allow-Origin": "*"})
        if key == "state":
            return Response.json(payload, headers={"Access-Control-Allow-Origin": "*"})
        if key in payload:
            return Response.json(payload[key], headers={"Access-Control-Allow-Origin": "*"})
        return Response("Not found", status=404)

    async def _state(self) -> dict:
        row = await self.env.DB.prepare(
            "SELECT payload FROM bot_state ORDER BY id DESC LIMIT 1"
        ).run()
        if not row.results:
            return {"meta": {"ts": None, "cycle": {}}}
        try:
            item = row.results[0]
            # D1 rows are JS proxies in Python Workers: attributes, not .get().
            raw = getattr(item, "payload", None) or item["payload"]
            return json.loads(str(raw))
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            return {"meta": {"ts": None, "cycle": {}}}
