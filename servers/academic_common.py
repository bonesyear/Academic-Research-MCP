"""Shared response helpers for independent academic MCP servers. HTTP lives in academic_http."""

import json
from pathlib import Path
import re
import site
import sys

ROOT = Path(__file__).resolve().parent.parent
VENDOR = str(ROOT / "vendor")
site.addsitedir(VENDOR)
sys.path.insert(0, VENDOR)

from academic_http import HttpError, begin_call, scrub_error


def _bounded(value, default=10, maximum=50):
    try:
        return max(1, min(int(value), maximum))
    except (TypeError, ValueError):
        return default


def _respond(callback):
    begin_call()
    try:
        return json.dumps(callback(), ensure_ascii=False, indent=2)
    except HttpError as exc:
        return json.dumps({"error": scrub_error(str(exc)), "status": exc.status,
                           "url": scrub_error(exc.url), "retryable": exc.retryable},
                          ensure_ascii=False, indent=2)
    except Exception as exc:
        return json.dumps({"error": scrub_error(exc)}, ensure_ascii=False, indent=2)


def _short_text(value, maximum=1500):
    if value is None:
        return ""
    text = re.sub(r"<[^>]+>", " ", str(value))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:maximum]