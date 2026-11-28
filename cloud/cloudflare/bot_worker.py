"""Cloudflare Worker: Telegram webhook + read-only state API.

No trading logic here. The Worker answers owner commands from the latest
snapshot in D1 and queues control commands for the scheduled GitHub Actions run.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from hmac import compare_digest
from urllib.parse import urlparse

from formatting import (
    bottom_keyboard,
    command_from_text,
    format_trade_event,
    handle_command,
)
from workers import Response, WorkerEntrypoint, fetch

PENDING_TTL = timedelta(minutes=15)
SNAPSHOT_TTL = timedelta(minutes=20)

API_COMMANDS = {
    "system/pause": "pause",
    "system/resume": "resume",
    "system/stop": "stop",
    "system/reset-stop": "reset_stop",
    "learning/promote": "learning_promote",
    "markets/scanner/run": "scan",
}


def _allowed(user_id: object, raw_list: str) -> bool:
    try:
        uid = int(user_id)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    allowed = {int(x) for x in raw_list.split(",") if x.strip().lstrip("-").isdigit()}
    return uid in allowed


def _text(value: object) -> str:
    return str(value) if value is not None else ""


def _field(obj: object, key: str) -> object:
    """Read a D1 field from either a Python mapping or a Workers JS proxy."""
    value = getattr(obj, key, None)
    if value is None and isinstance(obj, dict):
        value = obj.get(key)
    return value


def _parse_ts(value: object) -> datetime | None:
    raw = _text(value).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _is_stale(value: object, ttl: timedelta) -> bool:
    parsed = _parse_ts(value)
    return parsed is None or datetime.now(UTC) - parsed > ttl


def _changes(result: object) -> int | None:
    """Rows written by a D1 run() call, or None when the client does not report it."""
    for obj in (result, _field(result, "meta")):
        for key in ("changes", "rows_written"):
            value = _field(obj, key)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
    return None


async def _post(token: str, method: str, body: dict) -> bool:
    response = await fetch(
        f"https://api.telegram.org/bot{token}/{method}",
        method="POST",
        headers={"content-type": "application/json"},
        body=json.dumps(body),
    )
    text = await response.text()
    if '"ok":true' not in text:
        print(f"telegram {method} failed: {response.status} {text[:200]}")
        return False
    return True


async def _send(
    token: str, chat_id: object, text: str, keyboard: dict | None = None,
    *, bottom: bool = False,
) -> bool:
    body: dict = {"chat_id": chat_id, "text": text[:3500], "parse_mode": "HTML"}
    if keyboard:
        body["reply_markup"] = keyboard
    elif bottom:
        body["reply_markup"] = bottom_keyboard()
    return await _post(token, "sendMessage", body)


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
            expected = _text(getattr(self.env, "READ_TOKEN", ""))
            supplied = _text(request.headers.get("x-profitra-token"))
            if not expected or not compare_digest(supplied.encode(), expected.encode()):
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
        alerts = await self.env.DB.prepare(
            "SELECT id, message FROM alerts WHERE notified = 0 ORDER BY id LIMIT 10"
        ).run()
        sent = 0
        token = getattr(self.env, "TELEGRAM_BOT_TOKEN", "")
        chat_ids = [x for x in getattr(self.env, "ALLOWED_USER_IDS", "").split(",") if x.strip()]

        for row in rows.results or []:
            try:
                item = {key: getattr(row, key) for key in (
                    "id", "kind", "symbol", "amount", "price", "fee", "pnl", "payload"
                )}
                ok = True
                for chat_id in chat_ids:
                    ok = await _send(token, int(chat_id), format_trade_event(item), bottom=True) and ok
                if ok:
                    await self.env.DB.prepare(
                        "UPDATE trade_events SET notified = 1 WHERE id = ?"
                    ).bind(_field(row, "id")).run()
                    sent += 1
            except Exception as exc:  # noqa: BLE001 - keep cron alive on one bad row
                print(f"trade notification failed: {type(exc).__name__}")
        for row in alerts.results or []:
            try:
                ok = True
                for chat_id in chat_ids:
                    ok = await _send(token, int(chat_id), _text(_field(row, "message")), bottom=True) and ok
                if ok:
                    await self.env.DB.prepare(
                        "UPDATE alerts SET notified = 1 WHERE id = ?"
                    ).bind(_field(row, "id")).run()
                    sent += 1
            except Exception as exc:  # noqa: BLE001
                print(f"alert notification failed: {type(exc).__name__}")
        return {"sent": sent}

    async def _telegram(self, request, secret: str):
        expected = _text(getattr(self.env, "WEBHOOK_SECRET", ""))
        if not expected or not compare_digest(_text(secret).encode(), expected.encode()):
            return Response("Unauthorized", status=401)

        # Telegram's own secret_token header is optional, but if configured it
        # must match — an empty or missing header is never accepted.
        webhook_token = _text(getattr(self.env, "TELEGRAM_WEBHOOK_SECRET_TOKEN", ""))
        if webhook_token and not compare_digest(
            _text(request.headers.get("x-telegram-bot-api-secret-token")).encode(),
            webhook_token.encode(),
        ):
            return Response("Unauthorized", status=401)

        try:
            update = json.loads(await request.text())
        except Exception:
            return Response("Bad request", status=400)
        if not isinstance(update, dict):
            return Response("Bad request", status=400)

        # Telegram retries deliveries: remember each update_id before doing any
        # work so a retry never queues a second command.
        update_id = update.get("update_id")
        if update_id is not None:
            try:
                result = await self.env.DB.prepare(
                    "INSERT OR IGNORE INTO telegram_updates (update_id, ts) VALUES (?, ?)"
                ).bind(str(update_id), datetime.now(UTC).isoformat()).run()
                written = _changes(result)
            except Exception:  # noqa: BLE001 - keep serving if the dedupe table is missing
                written = None
            if written == 0:
                return Response.json({"ok": True, "duplicate": True})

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
                allowed = _allowed(user_id, allowed_raw)
                reply, _, keyboard = handle_command(command, state, allowed=allowed)
                if not allowed:
                    queued = None  # handle_command already returned the deny reply
                elif data == "mode:live" and not (state.get("system/mode") or {}).get(
                    "eligibility", {}
                ).get("eligible"):
                    queued = None
                    eligibility = (state.get("system/mode") or {}).get("eligibility") or {}
                    failed_gates = [
                        k for k, v in eligibility.items()
                        if k != "eligible" and not v
                    ]
                    reply = (
                        "⛔ Переход в LIVE заблокирован. Закрытые ворота: "
                        + (", ".join(failed_gates) or "неизвестно")
                        + ".\n\n" + reply
                    )
                else:
                    queued = "mode_paper" if data == "mode:paper" else "mode_live"
                    reply = (
                        "Запрос на переключение в "
                        + ("PAPER" if queued == "mode_paper" else "LIVE")
                        + " принят. Применится в ближайшем цикле.\n\n" + reply
                    )
            elif data == "learning:promote":
                command = "/mode"
                allowed = _allowed(user_id, allowed_raw)
                reply, _, keyboard = handle_command(command, state, allowed=allowed)
                if not allowed:
                    queued = None
                elif not (state.get("system/mode") or {}).get("eligibility", {}).get("eligible"):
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
        text = command_from_text(str(message.get("text") or ""))
        user_id = (message.get("from") or {}).get("id")
        chat_id = (message.get("chat") or {}).get("id")
        # Never log message text: it may contain owner confirmations or secrets.
        command = text.split(maxsplit=1)[0] if text.startswith("/") else "-"
        print(f"telegram update user={user_id} command={command}")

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
            "INSERT INTO commands (command, args, user_id, status, created_at) "
            "VALUES (?, ?, ?, 'PENDING', ?)"
        ).bind(command, args or "", str(user_id), datetime.now(UTC).isoformat()).run()

    async def _set_pending(self, user_id: object, action: str, payload: str) -> None:
        await self.env.DB.prepare(
            "INSERT INTO pending_actions (user_id, action, payload, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET action=excluded.action, "
            "payload=excluded.payload, created_at=excluded.created_at"
        ).bind(str(user_id), action, payload, datetime.now(UTC).isoformat()).run()

    async def _get_pending(self, user_id: object) -> dict | None:
        rows = await self.env.DB.prepare(
            "SELECT action, payload, created_at FROM pending_actions WHERE user_id = ?"
        ).bind(str(user_id)).run()
        if not rows.results:
            return None
        row = rows.results[0]
        if _is_stale(_field(row, "created_at"), PENDING_TTL):
            await self._clear_pending(user_id)
            return None
        return {"action": _field(row, "action"), "payload": _field(row, "payload")}

    async def _clear_pending(self, user_id: object) -> None:
        await self.env.DB.prepare(
            "DELETE FROM pending_actions WHERE user_id = ?"
        ).bind(str(user_id)).run()

    async def _api(self, request, key: str):
        expected = _text(getattr(self.env, "READ_TOKEN", ""))
        supplied = _text(request.headers.get("x-profitra-token"))
        if not expected or not compare_digest(supplied.encode(), expected.encode()):
            return Response("Unauthorized", status=401)

        headers = {"Access-Control-Allow-Origin": "*"}
        if request.method == "POST":
            return await self._post_command(request, key)

        payload = await self._state()
        if key == "health":
            ts = _field(payload.get("meta") or {}, "ts")
            return Response.json({
                "healthy": True,
                "status": ((payload.get("system/status") or {}).get("system") or {}).get("status", "UNKNOWN"),
                "components": [],
                "meta": {"ts": ts, "stale": _is_stale(ts, SNAPSHOT_TTL)},
            }, headers=headers)
        if key == "state":
            return Response.json(payload, headers=headers)
        if key in payload:
            return Response.json(payload[key], headers=headers)
        return Response("Not found", status=404)

    async def _post_command(self, request, key: str):
        """Queue a frontend command; the same token gates reads and writes."""
        command = API_COMMANDS.get(key)
        if command is None and key != "system/mode":
            return Response("Not found", status=404)
        try:
            body = json.loads(await request.text() or "{}")
        except (ValueError, TypeError):
            body = {}
        if not isinstance(body, dict):
            body = {}
        reason = _text(body.get("reason")).strip()[:200]

        if key == "system/mode":
            mode = reason.upper()
            if mode not in ("PAPER", "LIVE"):
                return Response("Bad request: reason must be PAPER or LIVE", status=400)
            command = "mode_paper" if mode == "PAPER" else "mode_live"
        elif key == "system/reset-stop" and reason.lower() != "owner confirmed":
            return Response("Bad request: owner confirmation required", status=400)

        args = _text(body.get("args") or reason)[:200]
        # Token-gated API calls are attributed to the first configured owner.
        # The runner verifies this id against the same allow-list before acting.
        owner_id = next(
            (x.strip() for x in _text(getattr(self.env, "ALLOWED_USER_IDS", "")).split(",")
             if x.strip().isdigit()),
            "",
        )
        await self._queue(command, owner_id, args)
        return Response.json(
            {"queued": command, "status": "PENDING"},
            headers={"Access-Control-Allow-Origin": "*"},
        )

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
