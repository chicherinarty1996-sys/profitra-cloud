"""Apply cloud/cloudflare/schema_bot.sql (CREATE IF NOT EXISTS statements) to D1."""

from __future__ import annotations

import os
from pathlib import Path

import httpx

SCHEMA = Path(__file__).resolve().parents[2] / "cloud" / "cloudflare" / "schema_bot.sql"


def main() -> None:
    account = os.getenv("PROFITRA_CF_ACCOUNT_ID", "")
    database = os.getenv("PROFITRA_CF_D1_ID", "")
    token = os.getenv("PROFITRA_CF_API_TOKEN", "")
    if not all((account, database, token)):
        print("no Cloudflare D1 credentials; schema step skipped")
        return
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{account}"
        f"/d1/database/{database}/query"
    )
    statements = [s.strip() for s in SCHEMA.read_text(encoding="utf-8").split(";") if s.strip()]
    with httpx.Client(timeout=30) as client:
        headers = {"Authorization": f"Bearer {token}"}
        for sql in statements:
            if sql.upper().startswith("--"):
                continue
            response = client.post(url, headers=headers, json={"sql": sql})
            response.raise_for_status()
            body = response.json()
            if not body.get("success"):
                raise RuntimeError(f"D1 schema statement failed: {str(body.get('errors'))[:200]}")
    print(f"applied {len(statements)} D1 schema statements")


if __name__ == "__main__":
    main()
