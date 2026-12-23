#!/usr/bin/env python3
"""Serper adapter: Google search results and page scraping through serper.dev.

Ports serper-search-scrape-mcp-server 0.1.2 (MIT), which had no rate limit, retry, backoff or
timeout; academic_http owns those now. The hidden batch handler is public here (ADR-0023) and
still POSTs a bare JSON array to the same /search endpoint, capped at 10 queries.
"""

import os

from academic_common import _respond
from academic_http import fetch_json
from mcp.server.fastmcp import FastMCP


mcp = FastMCP("serper", log_level="ERROR")

SEARCH_URL = "https://google.serper.dev/search"
SCRAPE_URL = "https://scrape.serper.dev"
BATCH_LIMIT = 10


def _headers():
    key = os.environ.get("SERPER_API_KEY")
    if not key:
        raise RuntimeError("SERPER_API_KEY is not configured")
    return {"X-API-KEY": key, "Content-Type": "application/json"}


def _check_page_args(num, page):
    if num is not None and (isinstance(num, bool) or not isinstance(num, int)
                            or not 1 <= num <= 100):
        raise RuntimeError("num must be between 1 and 100")
    if page is not None and (isinstance(page, bool) or not isinstance(page, int) or page < 1):
        raise RuntimeError("page must be at least 1")


def _present(**params):
    """Node sent every field and let JSON.stringify drop the undefined ones."""
    return {name: value for name, value in params.items() if value is not None}


@mcp.tool()
def serper_google_search(q: str, gl: str, hl: str, location: str | None = None,
                         num: int | None = None, tbs: str | None = None,
                         page: int | None = None, autocorrect: bool | None = None) -> str:
    """Search Google through Serper and return the raw Serper payload. q is the query, gl the
    country code (for example "us") and hl the interface language (for example "en"); location,
    num (1-100), tbs, page (from 1) and autocorrect are passed through when given."""
    def run():
        if not q or not gl or not hl:
            raise RuntimeError("Search query and region code and language are required")
        _check_page_args(num, page)
        return fetch_json(SEARCH_URL, headers=_headers(), method="POST", idempotent=True,
                          body=_present(q=q, gl=gl, hl=hl, location=location, num=num, tbs=tbs,
                                        page=page, autocorrect=autocorrect))
    return _respond(run)


@mcp.tool()
def serper_batch_google_search(queries: list[dict]) -> str:
    """Run up to 10 Google searches in one upstream request. Each entry is a Serper query object
    and must carry q; gl and hl are recommended, as for serper_google_search; optional num must be
    an integer 1-100 and optional page an integer from 1. Returns the raw Serper array, one result
    object per query."""
    def run():
        if not isinstance(queries, list) or not queries:
            raise RuntimeError("Batch search requires at least one query")
        if len(queries) > BATCH_LIMIT:
            raise RuntimeError(f"Batch search accepts at most {BATCH_LIMIT} queries")
        for entry in queries:
            if not isinstance(entry, dict) or not entry.get("q"):
                raise RuntimeError("Every batch query must be an object with a non-empty q")
            _check_page_args(entry.get("num"), entry.get("page"))
        return fetch_json(SEARCH_URL, headers=_headers(), method="POST", idempotent=True,
                          body=queries)
    return _respond(run)


@mcp.tool()
def serper_scrape(url: str, include_markdown: bool = False) -> str:
    """Scrape one page through Serper and return the raw Serper payload. include_markdown asks
    for markdown instead of plain text."""
    def run():
        if not url:
            raise RuntimeError("URL is required for scraping")
        return fetch_json(SCRAPE_URL, headers=_headers(), method="POST", idempotent=True,
                          body={"url": url, "includeMarkdown": include_markdown})
    return _respond(run)


if __name__ == "__main__":
    mcp.run()
