"""Yandex Cloud Functions entry point for the scheduled PROFITRA cycle."""

from __future__ import annotations

import json

from profitra.cloud_sync import run_once


async def handler(event: dict, context: object) -> dict:
    result = await run_once()
    return {
        "statusCode": 200,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(result, default=str),
    }
