#!/usr/bin/env python3
"""OpenCitations citation and reference expansion MCP server."""

import os
import re
import urllib.parse

from academic_common import _bounded, _respond
from academic_http import fetch_json
from mcp.server.fastmcp import FastMCP


mcp = FastMCP("opencitations", log_level="ERROR")
OPENCITATIONS_TOKEN = os.environ.get("OPENCITATIONS_ACCESS_TOKEN", "")


def _opencitations_query(kind: str, doi: str, limit: int):
    normalized = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", "", doi.strip(),
                        flags=re.IGNORECASE)
    identifier = "doi:" + urllib.parse.quote(normalized, safe="")
    headers = {"authorization": OPENCITATIONS_TOKEN} if OPENCITATIONS_TOKEN else {}
    data = fetch_json(f"https://api.opencitations.net/index/v2/{kind}/{identifier}", headers=headers)
    cap = _bounded(limit, 20, 200)
    return {
        "doi": doi,
        "kind": kind,
        "total_available": len(data),
        "returned": min(len(data), cap),
        "results": data[:cap],
    }


@mcp.tool()
def opencitations_citations(doi: str, limit: int = 20) -> str:
    """Find later works citing a DOI using OpenCitations; useful for citation expansion."""
    return _respond(lambda: _opencitations_query("citations", doi, limit))


@mcp.tool()
def opencitations_references(doi: str, limit: int = 20) -> str:
    """Find works referenced by a DOI using OpenCitations; useful for literature mapping."""
    return _respond(lambda: _opencitations_query("references", doi, limit))


if __name__ == "__main__":
    mcp.run()
