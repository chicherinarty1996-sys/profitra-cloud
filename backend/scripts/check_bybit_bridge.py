"""Read-only check that signed Bybit requests reach the RF relay from CI."""

from __future__ import annotations

import asyncio

from profitra.config import get_settings
from profitra.exchanges.bybit import BybitPrivateAdapter


async def main() -> None:
    settings = get_settings()
    adapter = BybitPrivateAdapter(
        api_key=settings.bybit_api_key,
        api_secret=settings.bybit_api_secret,
        enabled=True,
        testnet=settings.bybit_testnet,
        bridge_url=settings.bybit_bridge_url,
        bridge_token=settings.bybit_bridge_token,
    )
    try:
        balances = await adapter.balances()
        print(f"BRIDGE_OK coins={len(balances)} nonzero={sum(1 for v in balances.values() if v > 0)}")
    except Exception as exc:  # noqa: BLE001 - report and fail the CI check
        print(f"BRIDGE_FAIL {type(exc).__name__}: {str(exc)[:150]}")
        raise SystemExit(1) from exc
    finally:
        await adapter.close()


if __name__ == "__main__":
    asyncio.run(main())
