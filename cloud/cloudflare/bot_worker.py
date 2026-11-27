"""Cloudflare Worker: Telegram webhook + read-only state API.

No trading logic here. The Worker answers owner commands from the latest
snapshot in D1 and queues control commands for the scheduled GitHub Actions run.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import urlparse

from workers import Response, WorkerEntrypoint, fetch

from formatting import (
    bottom_keyboard,
    command_from_text,
    format_trade_event,
    handle_command,
)


def _allowed(user_id: object, raw_list: str) -> bool:
    try:
        uid = int(user_id)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    allowed = {int(x) for x in raw_list.split(",") if x.strip().lstrip("-").isdigit()}
    return uid in allowed


async def _post(token: str, method: str, body: dict) -> None:
    response = await fetch(
        f"https://api.telegram.org/bot{token}/{method}",
        method="POST",
        headers={"content-type": "application/json"},
        body=json.dumps(body),
    )
    text = await response.text()
    if '"ok":true' not in text:
        print(f"telegram {method} failed: {response.status} {text[:200]}")


async def _send(
    token: str, chat_id: object, text: str, keyboard: dict | None = None,
    *, bottom: bool = False,
) -> None:
    body: dict = {"chat_id": chat_id, "text": text[:3500], "parse_mode": "HTML"}
    if keyboard:
        body["reply_markup"] = keyboard
    elif bottom:
        body["reply_markup"] = bottom_keyboard()
    await _post(token, "sendMessage", body)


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

        if path.startswith("/proxy/bybit/"):
            target = path[len("/proxy/bybit/"):]
            if target not in ("tickers", "kline", "instruments-info"):
                return Response("Forbidden", status=403)
            query = urlparse(str(request.url)).query
            response = await fetch(
                f"https://api.bybit.com/v5/market/{target}" + (f"?{query}" if query else "")
            )
            return Response(await response.text(), headers={
                "content-type": "application/json",
                "Access-Control-Allow-Origin": "*",
            })

        if path == "/cron":
            if request.headers.get("x-profitra-token") != getattr(self.env, "READ_TOKEN", ""):
                return Response("Unauthorized", status=401)
            return Response.json(await self._notify_trades())

        if path.startswith("/api/"):
            return await self._api(request, path[5:])

        return Response("PROFITRA worker. Use /telegram/<secret> or /api/<endpoint>.", status=200)

    async def scheduled(self, controller, env, ctx):
        await self._notify_trades()

    async def _notify_trades(self) -> dict[str, int]:
        rows = await self.env.DB.prepare(
            "SELECT id, kind, symbol, amount, price, fee, pnl, payload "
            "FROM trade_events WHERE notified = 0 ORDER BY id LIMIT 10"
        ).run()
        sent = 0
        token = getattr(self.env, "TELEGRAM_BOT_TOKEN", "")
        for row in rows.results or []:
            try:
                item = {key: getattr(row, key) for key in (
                    "id", "kind", "symbol", "amount", "price", "fee", "pnl", "payload"
                )}
                chat_ids = [x for x in getattr(self.env, "ALLOWED_USER_IDS", "").split(",") if x.strip()]
                for chat_id in chat_ids:
                    await _send(token, int(chat_id), format_trade_event(item), bottom=True)
                await self.env.DB.prepare(
                    "UPDATE trade_events SET notified = 1 WHERE id = ?"
                ).bind(getattr(row, "id")).run()
                sent += 1
            except Exception as exc:  # noqa: BLE001 - keep cron alive on one bad row
                print(f"trade notification failed: {type(exc).__name__}")
        return {"sent": sent}

    async def _telegram(self, request, secret: str):
        if secret != getattr(self.env, "WEBHOOK_SECRET", ""):
            return Response("Unauthorized", status=401)
        try:
            update = json.loads(await request.text())
        except Exception:
            return Response("Bad request", status=400)

        token = getattr(self.env, "TELEGRAM_BOT_TOKEN", "")
        state = await self._state()
        allowed_raw = getattr(self.env, "ALLOWED_USER_IDS", "")

        callback = update.get("callback_query") or {}
        if callback:
            user_id = (callback.get("from") or {}).get("id")
            chat_id = ((callback.get("message") or {}).get("chat") or {}).get("id")
            await _post(token, "answerCallbackQuery", {
                "callback_query_id": callback.get("id", ""),
            })
            if chat_id is None:
                return Response.json({"ok": True})
            data = str(callback.get("data") or "")
            queued = None
            if data.startswith("menu:"):
                raw = data.split(":", 1)[1]
                command = raw if raw.startswith("/") else "/" + raw
                reply, queued, keyboard = handle_command(
                    command, state, allowed=_allowed(user_id, allowed_raw)
                )
            elif data in ("mode:paper", "mode:live"):
                command = "/mode"
                reply, _, keyboard = handle_command(
                    command, state, allowed=_allowed(user_id, allowed_raw)
                )
                if data == "mode:live" and not (state.get("system/mode") or {}).get("eligibility", {}).get("eligible"):
                    queued = None
                    reply = "⛔ Переход в LIVE заблокирован: не все ворота безопасности открыты.\n\n" + reply
                else:
                    queued = "mode_paper" if data == "mode:paper" else "mode_live"
                    reply = (
                        "Запрос на переключение в "
                        + ("PAPER" if queued == "mode_paper" else "LIVE")
                        + " принят. Применится в ближайшем цикле.\n\n" + reply
                    )
            elif data == "learning:promote":
                command = "/mode"
                reply, _, keyboard = handle_command(
                    command, state, allowed=_allowed(user_id, allowed_raw)
                )
                if not (state.get("system/mode") or {}).get("eligibility", {}).get("eligible"):
                    queued = None
                    reply = "⛔ Перенос уроков в LIVE заблокирован: ворота LIVE закрыты.\n\n" + reply
                else:
                    queued = "learning_promote"
                    reply = "Запрос на перенос уроков в LIVE принят.\n\n" + reply
            elif data.startswith("sell:"):
                keyboard = None
                if not _allowed(user_id, allowed_raw):
                    reply = "Доступ только для владельца."
                else:
                    position_id = data.split(":", 1)[1]
                    positions = (state.get("portfolio") or {}).get("positions") or []
                    position = next((p for p in positions if str(p.get("id")) == position_id), None)
                    if position is None:
                        reply = "Позиция не найдена — обновите портфель."
                    else:
                        await self._set_pending(user_id, "sell", json.dumps({
                            "position_id": position_id,
                            "symbol": position.get("symbol"),
                            "available": float(position.get("amount") or 0),
                        }))
                        reply = (
                            f"Введите количество {position.get('symbol')} для продажи "
                            f"(доступно {float(position.get('amount') or 0):.6f})."
                        )
            else:
                reply, queued, keyboard = handle_command(
                    "/help", state, allowed=_allowed(user_id, allowed_raw)
                )
            await self._queue(queued, user_id)
            await _send(token, chat_id, reply, keyboard)
            return Response.json({"ok": True})

        message = update.get("message") or {}
        print(f"update chat={message.get('chat', {}).get('id')} user={(message.get('from') or {}).get('id')} "
              f"text={message.get('text')}")
        text = command_from_text(str(message.get("text") or ""))
        user_id = (message.get("from") or {}).get("id")
        chat_id = (message.get("chat") or {}).get("id")

        queued_args = ""
        pending = await self._get_pending(user_id) if not text.startswith("/") else None
        if pending and pending.get("action") == "sell":
            await self._clear_pending(user_id)
            try:
                payload = json.loads(pending.get("payload") or "{}")
                amount = float(text)
                available = float(payload.get("available") or 0)
                if not 0 < amount <= available + 1e-9:
                    raise ValueError("bad amount")
            except (ValueError, TypeError):
                reply = "Нужно число больше нуля и не больше доступного количества. Запрос отменён."
                queued, keyboard = None, None
            else:
                queued = "sell"
                queued_args = f"{payload.get('position_id')}:{amount}"
                reply = (
                    f"Заявка на продажу {amount:.6f} {payload.get('symbol')} принята. "
                    f"Исполнится в ближайшем цикле; новые покупки приостановлены на 10 минут."
                )
                keyboard = None
        else:
            reply, queued, keyboard = handle_command(
                text, state, allowed=_allowed(user_id, allowed_raw)
            )
        await self._queue(queued, user_id, queued_args)
        if chat_id is not None:
            want_bottom = not keyboard or text.strip().lower() == "/start"
            await _send(
                token, chat_id, reply,
                None if want_bottom else keyboard,
                bottom=want_bottom,
            )
        return Response.json({"ok": True})

    async def _queue(self, command: str | None, user_id: object = "", args: str = "") -> None:
        if not command:
            return
        await self.env.DB.prepare(
            "INSERT INTO commands (command, args, status, created_at) VALUES (?, ?, 'PENDING', ?)"
        ).bind(command, args or str(user_id), datetime.now(timezone.utc).isoformat()).run()

    async def _set_pending(self, user_id: object, action: str, payload: str) -> None:
        await self.env.DB.prepare(
            "INSERT INTO pending_actions (user_id, action, payload, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET action=excluded.action, "
            "payload=excluded.payload, created_at=excluded.created_at"
        ).bind(str(user_id), action, payload, datetime.now(timezone.utc).isoformat()).run()

    async def _get_pending(self, user_id: object) -> dict | None:
        rows = await self.env.DB.prepare(
            "SELECT action, payload FROM pending_actions WHERE user_id = ?"
        ).bind(str(user_id)).run()
        if not rows.results:
            return None
        row = rows.results[0]
        return {"action": row.action, "payload": row.payload}

    async def _clear_pending(self, user_id: object) -> None:
        await self.env.DB.prepare(
            "DELETE FROM pending_actions WHERE user_id = ?"
        ).bind(str(user_id)).run()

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
