"""Run manually: reset PAPER history and set a fresh virtual balance."""

from __future__ import annotations

import asyncio
import json
import os

from profitra.config import get_settings
from profitra.db.base import create_tables, init_engine
from profitra.portfolio.maintenance import reset_paper_state


async def main() -> None:
    settings = get_settings()
    init_engine(settings.database_url)
    await create_tables()
    override = os.getenv("PAPER_RESET_CAPITAL")
    result = await reset_paper_state(float(override) if override else None)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
