#!/usr/bin/env python3
"""OpenAIRE research-product search MCP server with token rotation."""

import json
import os
from pathlib import Path
import tempfile
import threading
import time
import urllib.parse

from academic_common import _bounded, _respond, _short_text
from academic_http import HttpError, fetch_json
from mcp.server.fastmcp import FastMCP


mcp = FastMCP("openaire", log_level="ERROR")
OPENAIRE_REFRESH_TOKEN = os.environ.get("OPENAIRE_REFRESH_TOKEN", "")
OPENAIRE_TOKEN_CACHE = os.environ.get("OPENAIRE_TOKEN_CACHE", "")
_OPENAIRE_ACCESS = {"token": "", "expires_at": 0}
_OPENAIRE_LOCK = threading.Lock()
_OPENAIRE_LOCAL = threading.local()


def _candidate_refresh_tokens():
    candidates = []
    cached = ""
    if OPENAIRE_TOKEN_CACHE:
        try:
            data = json.loads(Path(OPENAIRE_TOKEN_CACHE).read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("refresh_token"), str):
                cached = data["refresh_token"]
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    for token in (cached, OPENAIRE_REFRESH_TOKEN):
        if token and token not in candidates:
            candidates.append(token)
    return candidates


def _token_rejected(exc):
    status = getattr(exc, "status", None)
    return isinstance(status, int) and 400 <= status < 500 and status != 429


def _save_openaire_refresh_token(refresh_token):
    if not OPENAIRE_TOKEN_CACHE or not refresh_token:
        return
    path = Path(OPENAIRE_TOKEN_CACHE)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    temporary = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"refresh_token": refresh_token}))
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass


def _openaire_token():
    """Exchange the offline token for a short-lived access token and persist rotation."""
    with _OPENAIRE_LOCK:
        now = int(time.time())
        if _OPENAIRE_ACCESS["token"] and _OPENAIRE_ACCESS["expires_at"] > now + 60:
            return _OPENAIRE_ACCESS["token"]
        candidates = _candidate_refresh_tokens()
        if not candidates:
            _OPENAIRE_LOCAL.note = ""
            return ""
        for refresh_token in candidates:
            url = (
                "https://services.openaire.eu/uoa-user-management/api/users/getAccessToken?"
                + urllib.parse.urlencode({"refreshToken": refresh_token})
            )
            try:
                data = fetch_json(url)
            except RuntimeError as exc:
                if not _token_rejected(exc):
                    # Timeout / 429 / 5xx may still rotate upstream: never replay another token.
                    _OPENAIRE_LOCAL.note = "unavailable"
                    return ""
                continue
            access_token = data.get("access_token", "") if isinstance(data, dict) else ""
            if not access_token:
                _OPENAIRE_LOCAL.note = "unavailable"
                return ""
            try:
                _save_openaire_refresh_token(data.get("refresh_token") or refresh_token)
            except OSError:
                # Caching a rotated token is best-effort; a read-only cache never fails the search.
                pass
            try:
                ttl = int(data.get("expires_in") or 600)
                if ttl <= 0:
                    ttl = 600
            except (TypeError, ValueError):
                ttl = 600
            _OPENAIRE_ACCESS.update({
                "token": access_token,
                "expires_at": now + ttl,
            })
            _OPENAIRE_LOCAL.note = ""
            return access_token
        _OPENAIRE_LOCAL.note = "rejected"
        return ""


def _openaire_item(item):
    pids = item.get("pids") or []
    doi = next((p.get("value") for p in pids if p.get("scheme", "").lower() == "doi"), None)
    urls = []
    for instance in item.get("instances") or []:
        urls.extend(instance.get("urls") or [])
    descriptions = item.get("descriptions") or []
    return {
        "id": item.get("id"),
        "type": item.get("type"),
        "title": item.get("mainTitle"),
        "doi": doi,
        "authors": [a.get("fullName") for a in (item.get("authors") or []) if a.get("fullName")],
        "publication_date": item.get("publicationDate"),
        "publisher": item.get("publisher"),
        "description": _short_text(descriptions[0] if descriptions else "", 1400),
        "access_right": (item.get("bestAccessRight") or {}).get("label"),
        "urls": list(dict.fromkeys(urls))[:15],
        "projects": item.get("projects") or [],
    }


@mcp.tool()
def openaire_search(query: str, limit: int = 10, product_type: str = "",
                    publication_year: int = 0, open_access_only: bool = False) -> str:
    """Search OpenAIRE publications, datasets, software and other research products."""
    def run():
        params = {
            "search": query,
            "pageSize": _bounded(limit, 10, 50),
        }
        if product_type:
            params["type"] = product_type
        if publication_year:
            params["publicationYear"] = int(publication_year)
        if open_access_only:
            params["accessRightLabel"] = '"Open Access"'
        _OPENAIRE_LOCAL.note = ""
        token = _openaire_token()
        note = getattr(_OPENAIRE_LOCAL, "note", "")
        url = "https://api.openaire.eu/graph/v3/research-products?" + urllib.parse.urlencode(params)
        if token:
            authentication = "token"
        elif note == "rejected":
            authentication = "anonymous (refresh token rejected)"
        elif note == "unavailable":
            authentication = "anonymous (token exchange unavailable)"
        else:
            authentication = "anonymous"
        try:
            data = fetch_json(url, headers={"Authorization": f"Bearer {token}"} if token else {})
        except HttpError as exc:
            # 401/403 is the typed signal; "Token expired" is OpenAIRE's own body phrase for the
            # cases it answers with another status, so matching it is deliberate, not transport coupling.
            if token and (exc.status in (401, 403) or "Token expired" in str(exc)):
                data = fetch_json(url)
                authentication = "anonymous (expired token ignored)"
            else:
                raise
        return {
            "header": data.get("header"),
            "authentication": authentication,
            "results": [_openaire_item(x) for x in data.get("results", [])],
        }
    return _respond(run)


if __name__ == "__main__":
    mcp.run()
