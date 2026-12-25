#!/usr/bin/env python3
"""OpenAlex MCP Server — Python MCP wrapper for OpenAlex REST API (7 tools)."""

import functools
import json
import os
import urllib.parse

from academic_common import _bounded
from academic_http import HttpError, begin_call, fetch_json, scrub_error
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("openalex", log_level="ERROR")
BASE = "https://api.openalex.org"
API_KEY = os.environ.get("OPENALEX_API_KEY", "")
try:
    TIMEOUT = float(os.environ.get("OPENALEX_TIMEOUT") or 120)
    if TIMEOUT <= 0:
        TIMEOUT = 120
except ValueError:
    TIMEOUT = 120


def _entity_path(kind, openalex_id):
    return f"{kind}/{urllib.parse.quote(openalex_id.strip(), safe='')}"


def _api(path):
    sep = "&" if "?" in path else "?"
    url = (f"{BASE}/{path}{sep}api_key={urllib.parse.quote(API_KEY, safe='')}"
           if API_KEY else f"{BASE}/{path}")
    try:
        return fetch_json(url, timeout=TIMEOUT)
    except HttpError as exc:
        return {"error": str(exc), "status": exc.status, "url": exc.url, "retryable": exc.retryable}


def _error(result):
    return json.dumps({"source": "openalex", "error": result["error"], "status": result.get("status"),
                       "url": result.get("url", ""), "retryable": result.get("retryable", False)},
                      ensure_ascii=False, indent=2)


def _guarded(tool):
    """Keep an unexpected exception inside OpenAlex's own scrubbed envelope."""
    @functools.wraps(tool)
    def wrapper(*args, **kwargs):
        begin_call()
        try:
            return tool(*args, **kwargs)
        except Exception as exc:
            return json.dumps({"source": "openalex", "error": scrub_error(exc)},
                              ensure_ascii=False, indent=2)
    return wrapper


def _q(params):
    parts = []
    for k, v in params.items():
        if v is not None:
            parts.append(f"{k}={urllib.parse.quote(str(v))}")
    return "&".join(parts)


def _summarize_work(work):
    """Compact agent-friendly view of one work; used only by search_works."""
    primary = work.get("primary_location") or {}
    authorships = work.get("authorships") or []
    authors = []
    for authorship in authorships[:10]:
        author = authorship.get("author") or {}
        authors.append({"id": author.get("id"), "display_name": author.get("display_name")})
    return {
        "id": work.get("id"),
        "doi": work.get("doi"),
        "title": work.get("display_name") or work.get("title"),
        "publication_date": work.get("publication_date"),
        "publication_year": work.get("publication_year"),
        "type": work.get("type"),
        "cited_by_count": work.get("cited_by_count"),
        "referenced_works_count": work.get("referenced_works_count"),
        "biblio": work.get("biblio"),
        "open_access": work.get("open_access"),
        "source": (primary.get("source") or {}).get("display_name"),
        "landing_page_url": primary.get("landing_page_url"),
        "pdf_url": primary.get("pdf_url"),
        "license": primary.get("license"),
        "version": primary.get("version"),
        "authors": authors,
        "author_count": len(authorships),
        "authors_truncated": len(authorships) > 10,
        "has_abstract": bool(work.get("abstract_inverted_index")),
    }


@mcp.tool()
@_guarded
def search_works(search: str, per_page: int = 10, page: int = 1, sort: str = "cited_by_count:desc", filter: str = "", detail: str = "summary") -> str:
    """Search OpenAlex works -- 2-3 short keywords best. detail='summary' (default) returns compact records; detail='full' returns complete work records. Returns at most 10 records."""
    if detail not in ("summary", "full"):
        return json.dumps({"source": "openalex", "error": f"Invalid detail value: {detail!r}. Must be 'summary' or 'full'."}, ensure_ascii=False, indent=2)
    size = _bounded(per_page, 10, 10)
    p = {"search": search, "per_page": size, "page": _bounded(page, 1, 1000000), "sort": sort}
    if filter:
        p["filter"] = filter
    result = _api(f"works?{_q(p)}")
    if result.get("error"):
        return _error(result)
    works = result.get("results", [])[:size]
    if detail == "summary":
        works = [_summarize_work(work) for work in works]
    return json.dumps({"meta": result.get("meta", {}), "results": works, "total": result.get("meta", {}).get("count", 0), "detail": detail}, ensure_ascii=False, indent=2)


@mcp.tool()
@_guarded
def search_authors(search: str, per_page: int = 10) -> str:
    """Search OpenAlex authors by name. Returns at most 10 records."""
    result = _api(f"authors?{_q({'search': search, 'per_page': _bounded(per_page, 10, 10)})}")
    if result.get("error"):
        return _error(result)
    return json.dumps({"meta": result.get("meta", {}), "results": result.get("results", [])[:_bounded(per_page, 10, 10)]}, ensure_ascii=False, indent=2)


@mcp.tool()
@_guarded
def search_institutions(search: str, per_page: int = 10) -> str:
    """Search OpenAlex institutions. Returns at most 10 records."""
    result = _api(f"institutions?{_q({'search': search, 'per_page': _bounded(per_page, 10, 10)})}")
    if result.get("error"):
        return _error(result)
    return json.dumps({"meta": result.get("meta", {}), "results": result.get("results", [])[:_bounded(per_page, 10, 10)]}, ensure_ascii=False, indent=2)


@mcp.tool()
@_guarded
def search_sources(search: str, per_page: int = 10) -> str:
    """Search OpenAlex sources (journals). Returns at most 10 records."""
    result = _api(f"sources?{_q({'search': search, 'per_page': _bounded(per_page, 10, 10)})}")
    if result.get("error"):
        return _error(result)
    return json.dumps({"meta": result.get("meta", {}), "results": result.get("results", [])[:_bounded(per_page, 10, 10)]}, ensure_ascii=False, indent=2)


@mcp.tool()
@_guarded
def get_work(openalex_id: str) -> str:
    """Get a single work by OpenAlex ID (e.g., W4392939809)."""
    result = _api(_entity_path("works", openalex_id))
    if result.get("error"):
        return _error(result)
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
@_guarded
def get_author(author_id: str) -> str:
    """Get a single author by OpenAlex ID (e.g., A5026375745)."""
    result = _api(_entity_path("authors", author_id))
    if result.get("error"):
        return _error(result)
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
@_guarded
def get_entity(entity_type: str, openalex_id: str) -> str:
    """Get any entity by type and ID. entity_type: sources|institutions|publishers|funders|topics."""
    valid = {"sources", "institutions", "publishers", "funders", "topics"}
    if entity_type not in valid:
        return f"Invalid entity_type. Must be one of: {', '.join(sorted(valid))}"
    result = _api(_entity_path(entity_type, openalex_id))
    if result.get("error"):
        return _error(result)
    return json.dumps(result, ensure_ascii=False, indent=2)


def main():
    mcp.run()


if __name__ == "__main__":
    main()