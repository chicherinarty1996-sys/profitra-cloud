"""PROFITRA process entry point: API + scheduler + Telegram bot in one cloud container."""

from __future__ import annotations

import argparse
import asyncio
import signal

import uvicorn

from profitra.api.app import create_app
from profitra.application import ProfitRaApplication
from profitra.config import get_settings
from profitra.core.logging import get_logger
from profitra.telegram.bot import ProfitraBot

logger = get_logger(__name__)


async def run(mode: str = "all") -> None:
    settings = get_settings()
    application = ProfitRaApplication(settings)
    bot: ProfitraBot | None = None

    if mode in ("worker", "telegram", "api", "all"):
        await application.initialize()
    if mode in ("telegram", "all"):
        bot = ProfitraBot(application)
        await bot.start()

    if mode in ("api", "all"):
        fastapi_app = create_app(application, settings)
        config = uvicorn.Config(
            fastapi_app, host=settings.api_host, port=settings.api_port,
            log_level=settings.log_level.lower(), access_log=False,
        )
        server = uvicorn.Server(config)
        server_task = asyncio.create_task(server.serve())
    else:
        server_task = None

    if mode == "worker":
        await application.start()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:  # Windows
            pass
    try:
        if server_task:
            await asyncio.wait([server_task, asyncio.create_task(stop_event.wait())],
                               return_when=asyncio.FIRST_COMPLETED)
        else:
            await stop_event.wait()
    finally:
        if server_task and not server_task.done():
            if "server" in locals():
                server.should_exit = True
            await server_task
        if bot:
            await bot.stop()
        await application.stop()
        logger.info("PROFITRA process exited cleanly")


def main() -> None:
    parser = argparse.ArgumentParser(description="PROFITRA autonomous trading platform")
    parser.add_argument("mode", nargs="?", default="all",
                        choices=["all", "api", "worker", "telegram"])
    args = parser.parse_args()
    asyncio.run(run(args.mode))


if __name__ == "__main__":
    main()
