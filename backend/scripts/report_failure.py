"""Report a failed scheduled cycle to D1 so the Worker cron notifies the owner.

Used only from the GitHub Actions `if: failure()` step. No secrets are printed.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

import httpx


def main() -> None:
    account = os.getenv("PROFITRA_CF_ACCOUNT_ID", "")
    database = os.getenv("PROFITRA_CF_D1_ID", "")
    token = os.getenv("PROFITRA_CF_API_TOKEN", "")
    if not all((account, database, token)):
        print("no Cloudflare D1 credentials; failure alert skipped")
        return
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{account}"
        f"/d1/database/{database}/query"
    )
    run_url = (
        f"{os.getenv('GITHUB_SERVER_URL', 'https://github.com')}/"
        f"{os.getenv('GITHUB_REPOSITORY', '')}/actions/runs/{os.getenv('GITHUB_RUN_ID', '')}"
    )
    workflow = os.getenv("GITHUB_WORKFLOW", "PROFITRA cycle")
    message = f"⚠️ PROFITRA: {workflow} завершился ошибкой. {run_url}"
    with httpx.Client(timeout=20) as client:
        headers = {"Authorization": f"Bearer {token}"}
        client.post(url, headers=headers, json={
            "sql": "CREATE TABLE IF NOT EXISTS alerts "
                   "(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, "
                   "message TEXT NOT NULL, notified INTEGER NOT NULL DEFAULT 0)",
        })
        response = client.post(url, headers=headers, json={
            "sql": "INSERT INTO alerts (ts, message) VALUES (?, ?)",
            "params": [datetime.now(UTC).isoformat(), message],
        })
        response.raise_for_status()


if __name__ == "__main__":
    main()
