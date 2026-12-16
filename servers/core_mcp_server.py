#!/usr/bin/env python3
"""CORE open-access repository search and output MCP server."""

import os
import urllib.parse

from academic_common import _bounded, _respond, _short_text
from academic_http import fetch_json
from mcp.server.fastmcp import FastMCP


mcp = FastMCP("core", log_level="ERROR")
CORE_KEY = os.environ.get("CORE_API_KEY", "")


def _core_item(item):
    full_text = item.get("fullText") or item.get("full_text") or ""
    return {
        "id": item.get("id"),
        "doi": item.get("doi"),
        "title": item.get("title"),
        "authors": item.get("authors"),
        "year": item.get("yearPublished") or item.get("year_published"),
        "document_type": item.get("documentType") or item.get("document_type"),
        "abstract": _short_text(item.get("abstract"), 1200),
        "download_url": item.get("downloadUrl") or item.get("download_url"),
        "source_fulltext_urls": item.get("sourceFulltextUrls") or item.get("source_fulltext_urls"),
        "full_text_available": bool(full_text or item.get("downloadUrl") or item.get("download_url")),
    }


@mcp.tool()
def core_search(query: str, limit: int = 10, offset: int = 0) -> str:
    """Search CORE open-access repository outputs by research topic or keywords."""
    def run():
        if not CORE_KEY:
            raise RuntimeError("CORE_API_KEY is not configured")
        params = urllib.parse.urlencode({
            "q": query,
            "limit": _bounded(limit, 10, 50),
            "offset": max(0, int(offset)),
        })
        data = fetch_json(
            "https://api.core.ac.uk/v3/search/outputs/?" + params,
            headers={"Authorization": f"Bearer {CORE_KEY}"},
        )
        return {
            "total_hits": data.get("totalHits"),
            "limit": data.get("limit"),
            "offset": data.get("offset"),
            "results": [_core_item(x) for x in data.get("results", [])],
        }
    return _respond(run)


@mcp.tool()
def core_get_output(output_id: str, include_full_text: bool = False, max_chars: int = 12000) -> str:
    """Get a CORE output by ID, optionally including truncated open full text."""
    def run():
        if not CORE_KEY:
            raise RuntimeError("CORE_API_KEY is not configured")
        identifier = urllib.parse.quote(str(output_id), safe="")
        item = fetch_json(
            f"https://api.core.ac.uk/v3/outputs/{identifier}",
            headers={"Authorization": f"Bearer {CORE_KEY}"},
        )
        result = _core_item(item)
        if include_full_text:
            text = item.get("fullText") or item.get("full_text") or ""
            cap = _bounded(max_chars, 12000, 50000)
            result["full_text"] = text[:cap]
            result["full_text_truncated"] = len(text) > cap
        return result
    return _respond(run)


if __name__ == "__main__":
    mcp.run()
