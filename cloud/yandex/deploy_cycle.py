"""Deploy the scheduled PROFITRA cycle to Yandex Cloud Functions via REST.

Run from GitHub Actions: configuration comes from repository secrets/variables,
so no secret value ever lands in the repository or in this script's output.
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import zipfile
from pathlib import Path

import httpx
from deploy_bridge import (
    FUNCTIONS_API,
    SECRETS,
    _find_function,
    _iam_token,
    _wait,
)

ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(__file__).resolve().parent / "cycle_handler"
BACKEND = ROOT / "backend"
TRIGGERS_API = "https://serverless-triggers.api.cloud.yandex.net/triggers/v1"
FUNCTION_NAME = "profitra-cycle"
TRIGGER_NAME = "profitra-cycle-10m"
CRON = "0/10 * ? * * *"

ENV_KEYS = (
    "PROFITRA_ENVIRONMENT",
    "PROFITRA_INITIAL_CAPITAL",
    "PROFITRA_TRADING_MODE",
    "PROFITRA_LIVE_TRADING_ENABLED",
    "PROFITRA_LIVE_USE_PAPER_PARAMS",
    "PROFITRA_EXCHANGE_PUBLIC",
    "PROFITRA_EXCHANGE_PRIVATE",
    "PROFITRA_BYBIT_CATEGORY",
    "PROFITRA_PAIRS_LIST",
    "PROFITRA_MARKET_UNIVERSE_SIZE",
    "PROFITRA_MARKET_CANDIDATES_PER_CYCLE",
    "PROFITRA_MAX_OPPORTUNITIES_PER_CYCLE",
    "PROFITRA_MANUAL_SELL_COOLDOWN_MINUTES",
    "PROFITRA_PAIRS_ENABLED",
    "PROFITRA_GRID_ENABLED",
    "PROFITRA_BYBIT_TESTNET",
    "PROFITRA_BYBIT_API_KEY",
    "PROFITRA_BYBIT_API_SECRET",
    "PROFITRA_BYBIT_BRIDGE_URL",
    "PROFITRA_BYBIT_BRIDGE_TOKEN",
    "PROFITRA_DATABASE_URL",
    "PROFITRA_API_TOKEN",
    "PROFITRA_TELEGRAM_ALLOWED_USER_IDS",
    "PROFITRA_CF_ACCOUNT_ID",
    "PROFITRA_CF_D1_ID",
    "PROFITRA_CF_API_TOKEN",
    "PROFITRA_RISK_MAX_POSITION_PCT",
    "PROFITRA_QUOTE_MAX_AGE_SECONDS",
)


def _require(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"Missing required configuration: {name}")
    return value


def _package() -> str:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(SOURCE / "handler.py", arcname="handler.py")
        archive.write(
            Path(__file__).resolve().parent / "requirements_cycle.txt",
            arcname="requirements.txt",
        )
        package = BACKEND / "profitra"
        for path in package.rglob("*.py"):
            archive.write(path, arcname=str(path.relative_to(BACKEND)).replace("\\", "/"))
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _environment() -> dict[str, str]:
    env = {key: os.getenv(key, "").strip() for key in ENV_KEYS}
    env["PROFITRA_STATE_DIR"] = "/tmp/profitra-state"  # noqa: S108 - function's writable dir
    env["PROFITRA_BACKUP_DIR"] = "/tmp/profitra-backups"  # noqa: S108 - function's writable dir
    env["PROFITRA_NEWS_ENABLED"] = "false"
    if not env.get("PROFITRA_INITIAL_CAPITAL"):
        env["PROFITRA_INITIAL_CAPITAL"] = "5.0"
    missing = [key for key in (
        "PROFITRA_DATABASE_URL", "PROFITRA_API_TOKEN",
        "PROFITRA_CF_ACCOUNT_ID", "PROFITRA_CF_D1_ID", "PROFITRA_CF_API_TOKEN",
    ) if not env.get(key)]
    if missing:
        raise SystemExit("Missing configuration: " + ", ".join(missing))
    return {key: value for key, value in env.items() if value}


def _service_account_id() -> str:
    explicit = os.getenv("PROFITRA_YC_SA_ID", "").strip()
    if explicit:
        return explicit
    key_path = Path(os.getenv("PROFITRA_YC_KEY_FILE", "").strip() or str(SECRETS / "yc-key.json"))
    key = json.loads(key_path.read_text(encoding="utf-8"))
    return str(key["service_account_id"])


def _find_trigger(client: httpx.Client, folder_id: str) -> str | None:
    listing = client.get(f"{TRIGGERS_API}/triggers", params={"folderId": folder_id}).json()
    for item in listing.get("triggers") or []:
        if item.get("name") == TRIGGER_NAME:
            return str(item["id"])
    return None


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else "deploy"
    folder_id = _require("PROFITRA_YC_FOLDER_ID")
    key_json = os.getenv("PROFITRA_YC_KEY_JSON", "").strip()
    if key_json:
        key = json.loads(key_json)
        key_path = Path(os.getenv("PROFITRA_YC_KEY_FILE", "").strip() or str(SECRETS / "yc-key.json"))
        key_path.parent.mkdir(parents=True, exist_ok=True)
        key_path.write_text(json.dumps(key), encoding="utf-8")
    iam = _iam_token(Path(os.getenv("PROFITRA_YC_KEY_FILE", "").strip() or str(SECRETS / "yc-key.json")))
    client = httpx.Client(headers={"Authorization": f"Bearer {iam}"}, timeout=90)

    function_id = _find_function(client, folder_id, FUNCTION_NAME)
    if function_id is None:
        created = client.post(
            f"{FUNCTIONS_API}/functions",
            json={"folderId": folder_id, "name": FUNCTION_NAME},
        ).json()
        function_id = str(_wait(client, created).get("response", {}).get("id", ""))
        if not function_id:
            raise SystemExit("Could not create function")
    print("function ready", function_id, flush=True)

    sa_id = _service_account_id()
    _wait(client, client.post(
        f"{FUNCTIONS_API}/functions/{function_id}:setAccessBindings",
        json={"accessBindings": [{
            "roleId": "functions.functionInvoker",
            "subject": {"id": sa_id, "type": "serviceAccount"},
        }]},
    ).json())
    print("access bindings ready", flush=True)

    version = client.post(
        f"{FUNCTIONS_API}/versions",
        json={
            "functionId": function_id,
            "runtime": "python312",
            "entrypoint": "handler.handler",
            "resources": {"memory": "134217728"},
            "executionTimeout": "600s",
            "environment": _environment(),
            "content": _package(),
        },
        timeout=180,
    ).json()
    print("version submitted", version.get("id"), flush=True)
    created = _wait(client, version)
    version_id = str((created.get("response") or {}).get("id", ""))
    if not version_id:
        raise SystemExit(f"Version was not created: {str(created)[:200]}")
    print("version ready", version_id, flush=True)

    if command == "no-timer":
        print("function_id", function_id)
        return

    if _find_trigger(client, folder_id) is None:
        trigger = client.post(
            f"{TRIGGERS_API}/triggers",
            json={
                "folderId": folder_id,
                "name": TRIGGER_NAME,
                "rule": {"timer": {
                    "cronExpression": CRON,
                    "payload": "profitra-cycle",
                    "invokeFunction": {
                        "functionId": function_id,
                        "functionTag": "$latest",
                        "serviceAccountId": sa_id,
                    },
                }},
            },
        ).json()
        _wait(client, trigger)

    print("function_id", function_id)
    print("invoke_url", f"https://functions.yandexcloud.net/{function_id}")
    print("cron", CRON)


if __name__ == "__main__":
    main()
