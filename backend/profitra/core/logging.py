"""Structured JSON logging with secret redaction."""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar
from datetime import UTC
from typing import Any

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

_SECRET_PATTERNS = (
    re.compile(r"(api[_-]?key|token|secret|password|authorization)\s*[:=]\s*[^\s,&}\"']+", re.I),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.I),
)


def _mask(match: re.Match[str]) -> str:
    original = match.group(0)
    if original.lower().startswith("bearer "):
        return "Bearer ***REDACTED***"
    key = original.split(":", 1)[0].split("=", 1)[0].strip()
    return f"{key}=***REDACTED***"


def redact(value: str) -> str:
    for pattern in _SECRET_PATTERNS:
        value = pattern.sub(_mask, value)
    return value


class JsonFormatter(logging.Formatter):
    RESERVED = {
        "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
        "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
        "created", "msecs", "relativeCreated", "thread", "threadName",
        "processName", "process", "taskName",
    }

    def format(self, record: logging.LogRecord) -> str:
        import json
        from datetime import datetime

        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
            "request_id": request_id_var.get(),
        }
        for key, value in record.__dict__.items():
            if key not in self.RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(level: str = "INFO", *, json_output: bool = True) -> None:
    handler: logging.Handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter() if json_output else logging.Formatter(
        "%(asctime)s %(levelname)-8s %(name)s | %(message)s"
    ))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for noisy in ("httpx", "httpcore", "aiosqlite", "apscheduler.executors.default"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
