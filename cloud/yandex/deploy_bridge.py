"""Deploy the Bybit relay to Yandex Cloud Functions via REST (no `yc` CLI).

Usage (from the repository root, backend venv with httpx and pyjwt installed):
    python cloud/yandex/deploy_bridge.py deploy

Credentials come from .secrets/yc-key.json (service account authorized key) or
YC_IAM_TOKEN in .secrets/yc.env. The relay shared secret lives in
.secrets/bridge.env. Neither value is ever printed.

New Yandex ID OAuth tokens are not accepted by the IAM API since 2026-06-01,
so a service account authorized key is used instead.
"""

from __future__ import annotations

import base64
import io
import json
import os
import secrets
import sys
import time
import zipfile
from pathlib import Path

import httpx
import jwt

ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(__file__).resolve().parent / "bybit_bridge"
SECRETS = ROOT / ".secrets"
FUNCTION_NAME = "profitra-bybit-bridge"
FUNCTIONS_API = "https://serverless-functions.api.cloud.yandex.net/functions/v1"
IAM_API = "https://iam.api.cloud.yandex.net/iam/v1/tokens"
MANAGER_API = "https://resource-manager.api.cloud.yandex.net/resource-manager/v1"


def _read_secret(name: str, file: str) -> str:
    value = os.getenv(name, "").strip()
    if value:
        return value
    path = SECRETS / file
    if not path.exists():
        return ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _require(value: str, message: str) -> str:
    if not value:
        raise SystemExit(message)
    return value


def _iam_token(key_path: Path) -> str:
    """Exchange a service account authorized key for a short-lived IAM token."""
    _require(str(key_path), "Set YC_KEY_FILE to the service account key path")
    if not key_path.exists():
        raise SystemExit(f"Service account key not found: {key_path}")
    key = json.loads(key_path.read_text(encoding="utf-8"))
    now = int(time.time())
    signed = jwt.encode(
        {
            "aud": "https://iam.api.cloud.yandex.net/iam/v1/tokens",
            "iss": key["service_account_id"],
            "iat": now,
            "exp": now + 360,
        },
        key["private_key"],
        algorithm="PS256",
        headers={"kid": key["id"]},
    )
    response = httpx.post(IAM_API, json={"jwt": signed}, timeout=30)
    response.raise_for_status()
    return str(response.json()["iamToken"])


def _folder_id(client: httpx.Client) -> str:
    explicit = os.getenv("YC_FOLDER_ID", "").strip()
    if explicit:
        return explicit
    clouds = client.get(f"{MANAGER_API}/clouds").json().get("clouds") or []
    if not clouds:
        raise SystemExit("No Yandex Cloud available to this account")
    folders = client.get(
        f"{MANAGER_API}/folders", params={"cloudId": clouds[0]["id"]}
    ).json().get("folders") or []
    if not folders:
        raise SystemExit("No folder available in the cloud")
    preferred = next((f for f in folders if f.get("name") == "default"), folders[0])
    return str(preferred["id"])


def _wait(client: httpx.Client, operation: dict) -> dict:
    operation_id = str(operation.get("id", ""))
    if not operation_id:
        if operation.get("error") or operation.get("code"):
            raise SystemExit(
                f"Yandex API error: {operation.get('error') or operation.get('code')}: "
                f"{str(operation.get('message'))[:200]}"
            )
        return operation
    for _ in range(450):  # image builds with pandas/numpy can take several minutes
        current = client.get(
            f"https://operation.api.cloud.yandex.net/operations/{operation_id}"
        ).json()
        if current.get("done"):
            if current.get("error"):
                raise SystemExit(f"Yandex operation failed: {current['error']}")
            return current
        time.sleep(2)
    raise SystemExit(f"Timed out waiting for Yandex operation {operation_id}")


def _package() -> str:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ("handler.py", "requirements.txt"):
            archive.write(SOURCE / name, arcname=name)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _find_function(
    client: httpx.Client, folder_id: str, name: str | None = None
) -> str | None:
    listing = client.get(
        f"{FUNCTIONS_API}/functions", params={"folderId": folder_id}
    ).json()
    wanted = name or FUNCTION_NAME
    for item in listing.get("functions") or []:
        if item.get("name") == wanted:
            return str(item["id"])
    return None


def deploy(client: httpx.Client, folder_id: str, bridge_token: str) -> str:
    function_id = _find_function(client, folder_id)
    if function_id is None:
        created = client.post(
            f"{FUNCTIONS_API}/functions",
            json={"folderId": folder_id, "name": FUNCTION_NAME},
        ).json()
        function_id = str(_wait(client, created).get("response", {}).get("id", ""))
        if not function_id:
            raise SystemExit("Could not create function")
    _wait(client, client.post(
        f"{FUNCTIONS_API}/functions/{function_id}:setAccessBindings",
        json={"accessBindings": [{
            "roleId": "functions.functionInvoker",
            "subject": {"id": "allUsers", "type": "system"},
        }]},
    ).json())
    version = client.post(
        f"{FUNCTIONS_API}/versions",
        json={
            "functionId": function_id,
            "runtime": "python312",
            "entrypoint": "handler.handler",
            "resources": {"memory": "134217728"},
            "executionTimeout": "20s",
            "environment": {"BRIDGE_TOKEN": bridge_token},
            "content": _package(),
        },
        timeout=120,
    ).json()
    _wait(client, version)
    return function_id


def check(client: httpx.Client, function_id: str, bridge_token: str) -> None:
    url = f"https://functions.yandexcloud.net/{function_id}"
    response = client.post(url, json={
        "token": bridge_token,
        "method": "GET",
        "url": "https://api.bybit.com/v5/market/time",
        "headers": {"accept": "application/json"},
        "body": None,
    }, timeout=60)
    response.raise_for_status()
    result = response.json()
    print("relay_status", response.status_code)
    body = result.get("body")
    if isinstance(body, str):
        try:
            result = json.loads(body)
        except ValueError:
            pass
    print("bybit_status", result.get("status_code") or result.get("statusCode"))
    print("bybit_response", (result.get("text") or "")[:80])


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else "deploy"
    iam_token = _read_secret("YC_IAM_TOKEN", "yc.env")
    key_path = Path(os.getenv("YC_KEY_FILE", "").strip() or str(SECRETS / "yc-key.json"))
    if not iam_token:
        iam_token = _iam_token(key_path)
    bridge_token = _read_secret("PROFITRA_BYBIT_BRIDGE_TOKEN", "bridge.env")
    if not bridge_token:
        bridge_token = secrets.token_urlsafe(32)
        SECRETS.mkdir(exist_ok=True)
        (SECRETS / "bridge.env").write_text(
            f"PROFITRA_BYBIT_BRIDGE_TOKEN={bridge_token}\n", encoding="utf-8"
        )
        print("generated new relay token in .secrets/bridge.env")
    client = httpx.Client(headers={"Authorization": f"Bearer {iam_token}"}, timeout=60)
    if command == "check":
        function_id = _require(
            os.getenv("YC_FUNCTION_ID", "").strip(),
            "Set YC_FUNCTION_ID for check",
        )
        check(client, function_id, bridge_token)
        return
    folder_id = _folder_id(client)
    function_id = deploy(client, folder_id, bridge_token)
    print("function_id", function_id)
    print("invoke_url", f"https://functions.yandexcloud.net/{function_id}")
    check(client, function_id, bridge_token)


if __name__ == "__main__":
    main()
