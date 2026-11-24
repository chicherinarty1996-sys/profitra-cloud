"""Outbound Telegram notifications with throttling to avoid spam."""

from __future__ import annotations

import asyncio
import time

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from profitra.config import Settings, get_settings
from profitra.core.events import Event, EventBus, EventType
from profitra.core.logging import get_logger

logger = get_logger(__name__)


class NotificationService:
    def __init__(self, bot: Bot, settings: Settings | None = None, bus: EventBus | None = None) -> None:
        self.bot = bot
        self.settings = settings or get_settings()
        self.bus = bus or EventBus()
        self._last_sent: dict[str, float] = {}
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self.bus.subscribe()(self._on_event)
        self._task = asyncio.create_task(self._worker())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def notify(self, text: str, *, key: str, throttle_seconds: float = 60.0) -> None:
        now = time.monotonic()
        if now - self._last_sent.get(key, 0) < throttle_seconds:
            return
        self._last_sent[key] = now
        await self._queue.put(text[:3500])

    async def _on_event(self, event: Event) -> None:
        payload = event.payload
        if event.type == EventType.EMERGENCY_STOP:
            await self.notify(f"🛑 EMERGENCY STOP: {payload.get('reason')}", key="stop", throttle_seconds=0)
        elif event.type == EventType.TRADE_BLOCKED:
            await self.notify(
                f"⛔ Trade blocked: {payload.get('reason')} ({payload.get('intent', {}).get('symbol', '')})",
                key="block:" + str(payload.get("reason"))[:40], throttle_seconds=120,
            )
        elif event.type == EventType.LIMIT_REACHED:
            await self.notify(f"⚠️ Risk limit reached: {payload.get('reason')}", key="limit", throttle_seconds=300)
        elif event.type == EventType.POSITION_OPENED:
            await self.notify(
                f"📈 Opened {payload.get('symbol')} amount={payload.get('amount')} price={payload.get('price')}",
                key="position", throttle_seconds=30,
            )
        elif event.type == EventType.POSITION_CLOSED:
            await self.notify(
                f"📉 Closed {payload.get('symbol')} PnL={payload.get('pnl')}", key="position", throttle_seconds=30,
            )
        elif event.type == EventType.CRITICAL_ERROR:
            await self.notify(f"🔴 Critical error: {payload.get('error')}", key="critical", throttle_seconds=120)
        elif event.type == EventType.OPPORTUNITY_FOUND:
            await self.notify(
                f"🔎 Opportunity {payload.get('symbol')} score={payload.get('score')} "
                f"confidence={payload.get('confidence')}",
                key="opportunity", throttle_seconds=300,
            )
        elif event.type == EventType.SYSTEM_STARTED:
            await self.notify("✅ PROFITRA started", key="started", throttle_seconds=0)

    async def _worker(self) -> None:
        while True:
            text = await self._queue.get()
            for raw_id in filter(None, self.settings.telegram_allowed_user_ids.split(",")):
                try:
                    await self.bot.send_message(chat_id=int(raw_id), text=text)
                except (TelegramAPIError, ValueError) as exc:
                    logger.warning("telegram notification failed", extra={"error": str(exc)[:120]})
            self._queue.task_done()
