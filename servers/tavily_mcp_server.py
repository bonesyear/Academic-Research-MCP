#!/usr/bin/env python3
"""Tavily adapter: web search, page extraction, crawling, site mapping and async research.

Ports tavily-mcp 0.2.22 (MIT), which rendered prose; every backend in this release returns one JSON
string. academic_http owns retry, the deadline and redaction; this adapter owns the keyless headers,
the DEFAULT_PARAMETERS override, the country/time_range interaction, the 200-character crawl preview
and the research split (ADR-0021: submit + poll only, no SSE fallback).
"""

import json
import os
import time
import uuid

from academic_common import _bounded, _respond
from academic_http import HttpError, RetryPolicy, fetch_json
from mcp.server.fastmcp import FastMCP


mcp = FastMCP("tavily", log_level="ERROR")

BASE_URL = "https://api.tavily.com"
SESSION_ID = str(uuid.uuid4())
# 20 requests per minute, the limit the Node research tool description declared.
RESEARCH_INTERVAL = 3.0
POLL_INITIAL = 2.0
POLL_BACKOFF = 1.5
POLL_MAX = 10.0
CRAWL_PREVIEW = 200
# A keyless cap comes back as a recoverable envelope that already says what to do next, so a retry
# only burns the anonymous allowance.
KEYLESS_RETRY = RetryPolicy(attempts=1)


def _headers(key):
    headers = {"Content-Type": "application/json", "X-Session-Id": SESSION_ID}
    if key:
        headers["Authorization"] = f"Bearer {key}"
        headers["X-Client-Source"] = "MCP"
    else:
        headers["X-Tavily-Access-Mode"] = "keyless"
        headers["X-Client-Source"] = "tavily-mcp-keyless"
    human_id = os.environ.get("TAVILY_HUMAN_ID")
    if human_id:
        headers["X-Human-Id"] = human_id
    return headers


def _default_parameters():
    """Node read DEFAULT_PARAMETERS as JSON and ignored anything that was not an object."""
    raw = os.environ.get("DEFAULT_PARAMETERS")
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _present(**params):
    """Node sent every field and let JSON.stringify drop the undefined ones."""
    return {name: value for name, value in params.items() if value is not None}


def _call(path, body=None, *, method="POST", idempotent=False, min_interval=None):
    key = os.environ.get("TAVILY_API_KEY") or ""
    if key and body is not None:
        body = {**body, "api_key": key}
    return fetch_json(f"{BASE_URL}/{path}", headers=_headers(key), method=method, body=body,
                      idempotent=idempotent, min_interval=min_interval,
                      retry=None if key else KEYLESS_RETRY)


def _recoverable_envelope(exc):
    """Tavily answers a keyless cap or a key-only endpoint with a recoverable envelope inside a
    non-2xx body. The transport keeps only the first 400 bytes, so a longer envelope degrades to
    the plain failure envelope instead of failing to parse."""
    raw = str(exc)
    start = raw.find("{")
    if start < 0:
        return None
    try:
        error = json.loads(raw[start:]).get("error")
    except (json.JSONDecodeError, AttributeError):
        return None
    if not isinstance(error, dict) or not isinstance(error.get("code"), str):
        return None
    return {"error": error.get("message", ""), "error_code": error["code"], "recoverable": True,
            "retry_after_seconds": error.get("retry_after_seconds"),
            "next_actions": error.get("next_actions") or []}


def _tool(run):
    """_respond, plus the recoverable envelope, which must not reach a payload projection."""
    def guarded():
        try:
            return run()
        except HttpError as exc:
            envelope = _recoverable_envelope(exc)
            if envelope is None:
                raise
            return envelope
    return _respond(guarded)


def _crawl_page(page):
    raw = page.get("raw_content") or ""
    return {"url": page.get("url"), "raw_content": raw[:CRAWL_PREVIEW],
            "raw_content_truncated": len(raw) > CRAWL_PREVIEW}


@mcp.tool()
def tavily_search(query: str, search_depth: str | None = None, time_range: str | None = None,
                  max_results: int = 5, include_raw_content: bool | None = None,
                  include_domains: list[str] | None = None,
                  exclude_domains: list[str] | None = None, country: str | None = None,
                  start_date: str | None = None, end_date: str | None = None,
                  exact_match: bool | None = None) -> str:
    """Search the web through Tavily and return the raw payload: answer and results with title,
    url, content and optional raw_content. search_depth is basic/advanced/fast/ultra-fast,
    time_range is day/week/month/year and max_results is 5-20. start_date and end_date
    (YYYY-MM-DD) drop time_range, and country forces the general topic."""
    def run():
        params = {
            "query": query,
            "search_depth": search_depth,
            "topic": "general" if country else None,
            "time_range": time_range,
            "max_results": _bounded(max_results, 5, 20),
            "include_raw_content": include_raw_content,
            "include_domains": include_domains or [],
            "exclude_domains": exclude_domains or [],
            "country": country,
            "start_date": start_date,
            "end_date": end_date,
            "exact_match": exact_match,
        }
        defaults = _default_parameters()
        for name in params:
            if name in defaults:
                params[name] = defaults[name]
        if (params["start_date"] or params["end_date"]) and params["time_range"]:
            params["time_range"] = None
        body = {name: value for name, value in params.items()
                if value is not None and value != "" and value != []}
        return _call("search", body, idempotent=True)
    return _tool(run)


@mcp.tool()
def tavily_extract(urls: list[str], extract_depth: str | None = None, format: str | None = None,
                   query: str | None = None) -> str:
    """Extract page content from one or more URLs and return the raw payload. extract_depth is
    basic/advanced (advanced also reads tables and embedded content), format is markdown/text, and
    query reranks the returned chunks by relevance."""
    def run():
        body = _present(urls=urls, extract_depth=extract_depth, format=format, query=query)
        return _call("extract", body, idempotent=True)
    return _tool(run)


@mcp.tool()
def tavily_crawl(url: str, max_depth: int | None = None, max_breadth: int | None = None,
                 limit: int | None = None, instructions: str | None = None,
                 select_paths: list[str] | None = None, select_domains: list[str] | None = None,
                 allow_external: bool | None = None, extract_depth: str | None = None,
                 format: str | None = None) -> str:
    """Crawl a site from a base URL. Returns base_url and one entry per crawled page with a
    200-character raw_content preview. select_paths and select_domains are regex filters, and
    extract_depth and format control the extracted text."""
    def run():
        body = _present(url=url, max_depth=max_depth, max_breadth=max_breadth, limit=limit,
                        instructions=instructions, select_paths=select_paths,
                        select_domains=select_domains, allow_external=allow_external,
                        extract_depth=extract_depth, format=format, chunks_per_source=3)
        data = _call("crawl", body, idempotent=True)
        return {"base_url": data.get("base_url"),
                "results": [_crawl_page(page) for page in data.get("results") or []]}
    return _tool(run)


@mcp.tool()
def tavily_map(url: str, max_depth: int | None = None, max_breadth: int | None = None,
               limit: int | None = None, instructions: str | None = None,
               select_paths: list[str] | None = None, select_domains: list[str] | None = None,
               allow_external: bool | None = None) -> str:
    """Map a site's structure from a base URL. Returns the raw payload: base_url and the list of
    discovered URLs. select_paths and select_domains are regex filters."""
    def run():
        body = _present(url=url, max_depth=max_depth, max_breadth=max_breadth, limit=limit,
                        instructions=instructions, select_paths=select_paths,
                        select_domains=select_domains, allow_external=allow_external)
        return _call("map", body, idempotent=True)
    return _tool(run)


@mcp.tool()
def tavily_research_submit(input: str, model: str = "auto") -> str:
    """Submit an async Tavily research task and return its request_id; read the report with
    tavily_research_poll. model is mini, pro or auto. Requires an API key."""
    def run():
        body = _present(input=input, model=model or "auto")
        try:
            data = _call("research", body, idempotent=False)
        except HttpError as exc:
            # The transport keeps only the first 400 bytes of the error body; the code sits near
            # its start.
            if exc.status == 400 and "research_stream_required" in str(exc):
                raise RuntimeError(
                    "This research model requires the streaming endpoint "
                    "(research_stream_required); this tool only supports submit and poll"
                ) from exc
            raise
        if not data.get("request_id"):
            raise RuntimeError("No request_id returned from research endpoint")
        return data
    return _tool(run)


@mcp.tool()
def tavily_research_poll(request_id: str, max_wait_seconds: int = 60) -> str:
    """Poll a submitted research task and return the raw payload with its status; call again until
    status is completed. Waits up to max_wait_seconds (90 at most) before returning a non-terminal
    status. Requires an API key."""
    def run():
        deadline = time.monotonic() + _bounded(max_wait_seconds, 60, 90)
        interval = POLL_INITIAL
        while True:
            data = _call(f"research/{request_id}", method="GET", idempotent=True,
                         min_interval=RESEARCH_INTERVAL)
            status = data.get("status")
            if status == "failed":
                raise RuntimeError("Research task failed")
            if status == "completed" or time.monotonic() >= deadline:
                return data
            time.sleep(interval)
            interval = min(interval * POLL_BACKOFF, POLL_MAX)
    return _tool(run)


if __name__ == "__main__":
    mcp.run()
