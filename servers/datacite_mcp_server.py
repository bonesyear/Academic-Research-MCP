#!/usr/bin/env python3
"""DataCite research-output search and DOI metadata MCP server."""

import urllib.parse

from academic_common import _bounded, _respond, _short_text
from academic_http import fetch_json
from mcp.server.fastmcp import FastMCP


mcp = FastMCP("datacite", log_level="ERROR")


def _datacite_item(item):
    attributes = item.get("attributes") or {}
    descriptions = attributes.get("descriptions") or []
    description = descriptions[0].get("description", "") if descriptions else ""
    return {
        "doi": attributes.get("doi"),
        "titles": attributes.get("titles") or [],
        "creators": [c.get("name") for c in (attributes.get("creators") or []) if c.get("name")],
        "publisher": attributes.get("publisher"),
        "publication_year": attributes.get("publicationYear"),
        "types": attributes.get("types") or {},
        "description": _short_text(description, 1400),
        "url": attributes.get("url"),
        "content_url": attributes.get("contentUrl"),
        "rights": attributes.get("rightsList") or [],
        "citation_count": attributes.get("citationCount"),
        "download_count": attributes.get("downloadCount"),
    }


@mcp.tool()
def datacite_search(query: str, limit: int = 10) -> str:
    """Search DataCite for datasets, software, preprints and other research outputs."""
    def run():
        params = urllib.parse.urlencode({
            "query": query,
            "page[size]": _bounded(limit, 10, 50),
        })
        data = fetch_json("https://api.datacite.org/dois?" + params)
        return {
            "total": (data.get("meta") or {}).get("total"),
            "results": [_datacite_item(x) for x in data.get("data", [])],
        }
    return _respond(run)


@mcp.tool()
def datacite_get_doi(doi: str) -> str:
    """Get one DataCite research output by DOI."""
    return _respond(lambda: _datacite_item(
        fetch_json("https://api.datacite.org/dois/" + urllib.parse.quote(doi.strip(), safe="")).get("data", {})
    ))


if __name__ == "__main__":
    mcp.run()
