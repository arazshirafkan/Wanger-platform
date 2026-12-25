"""JSON logs on stdout, with a last-resort filter for credentials."""

from __future__ import annotations

import json
import logging
import re
import sys

_SECRETS = re.compile(
    r"(wk_(?:live|test)_[A-Za-z0-9]+_|w[a-z]{2}_|\d{8,10}:AA|eyJ)[A-Za-z0-9_\-.]{10,}"
    r"|(?i:(?:password|secret|token|authorization|code)[\"']?\s*[=:]\s*[\"']?)[^\s,&\"']+"
)


def redact(text: str) -> str:
    return _SECRETS.sub("[redacted]", text)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        if record.exc_info:
            entry["exception"] = redact(self.formatException(record.exc_info))
        return json.dumps(entry, ensure_ascii=False)


def configure(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
    # Access logs would contain query strings (authorization codes); main.py logs paths only.
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("httpx").setLevel(logging.WARNING)
