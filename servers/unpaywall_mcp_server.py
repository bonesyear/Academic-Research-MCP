#!/usr/bin/env python3
"""Unpaywall legal open-access location MCP server."""

import os
import urllib.parse

from academic_common import _respond
from academic_http import CONTACT_EMAIL, fetch_json
from mcp.server.fastmcp import FastMCP


mcp = FastMCP("unpaywall", log_level="ERROR")


def _oa_location(location):
    return {
        "host_type": location.get("host_type"),
        "license": location.get("license"),
        "version": location.get("version"),
        "url": location.get("url"),
        "url_for_pdf": location.get("url_for_pdf"),
        "url_for_landing_page": location.get("url_for_landing_page"),
        "repository_institution": location.get("repository_institution"),
    }


@mcp.tool()
def unpaywall_lookup(doi: str) -> str:
    """Resolve a DOI to legal open-access copies, PDF links, versions and licenses."""
    def run():
        if not CONTACT_EMAIL:
            raise RuntimeError("ACADEMIC_CONTACT_EMAIL is not configured")
        identifier = urllib.parse.quote(doi.strip(), safe="")
        params = urllib.parse.urlencode({"email": CONTACT_EMAIL})
        data = fetch_json(f"https://api.unpaywall.org/v2/{identifier}?{params}")
        return {
            "doi": data.get("doi"),
            "title": data.get("title"),
            "year": data.get("year"),
            "is_open_access": data.get("is_oa"),
            "oa_status": data.get("oa_status"),
            "best_oa_location": _oa_location(data.get("best_oa_location") or {}),
            "oa_locations": [_oa_location(x) for x in data.get("oa_locations") or []],
        }
    return _respond(run)


if __name__ == "__main__":
    mcp.run()
