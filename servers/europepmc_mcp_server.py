#!/usr/bin/env python3
"""Europe PMC life-science search and open-fulltext MCP server."""

import re
import urllib.parse
import xml.etree.ElementTree as ET

from academic_common import _bounded, _respond, _short_text
from academic_http import fetch, fetch_json
from mcp.server.fastmcp import FastMCP


mcp = FastMCP("europepmc", log_level="ERROR")


class _NoDoctypeBuilder(ET.TreeBuilder):
    """The full text is untrusted upstream input; a DOCTYPE would enable entity expansion."""

    def doctype(self, name, pubid, system):
        raise ValueError(f"Europe PMC full text declared a DOCTYPE ({name}); refusing to parse it")


def _europepmc_item(item):
    links = (item.get("fullTextUrlList") or {}).get("fullTextUrl", [])
    return {
        "id": item.get("id"),
        "source": item.get("source"),
        "pmid": item.get("pmid"),
        "pmcid": item.get("pmcid"),
        "doi": item.get("doi"),
        "title": item.get("title"),
        "authors": item.get("authorString"),
        "year": item.get("pubYear"),
        "abstract": _short_text(item.get("abstractText"), 1600),
        "cited_by_count": item.get("citedByCount"),
        "is_open_access": item.get("isOpenAccess"),
        "publication_types": (item.get("pubTypeList") or {}).get("pubType", []),
        "full_text_links": links,
    }


@mcp.tool()
def europepmc_search(query: str, limit: int = 10, open_access_only: bool = False,
                     preprints_only: bool = False) -> str:
    """Search Europe PMC life-science papers, preprints, abstracts and open full text."""
    def run():
        clauses = [f"({query})"]
        if open_access_only:
            clauses.append("OPEN_ACCESS:Y")
        if preprints_only:
            clauses.append('SRC:"PPR"')
        params = urllib.parse.urlencode({
            "query": " AND ".join(clauses),
            "format": "json",
            "pageSize": _bounded(limit, 10, 100),
            "resultType": "core",
        })
        data = fetch_json("https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + params)
        return {
            "hit_count": data.get("hitCount"),
            "next_cursor_mark": data.get("nextCursorMark"),
            "results": [_europepmc_item(x) for x in (data.get("resultList") or {}).get("result", [])],
        }
    return _respond(run)


@mcp.tool()
def europepmc_get_fulltext(pmcid: str, max_chars: int = 20000) -> str:
    """Read open full text from Europe PMC by PMCID (for example PMC7029759)."""
    def run():
        normalized = pmcid.strip().upper()
        if not re.fullmatch(r"PMC\d+", normalized):
            raise RuntimeError("pmcid must look like PMC7029759")
        body = fetch(
            f"https://www.ebi.ac.uk/europepmc/webservices/rest/{normalized}/fullTextXML",
            headers={"Accept": "application/xml"},
        )
        root = ET.fromstring(body, parser=ET.XMLParser(target=_NoDoctypeBuilder()))
        content = root.find("body")
        if content is None:
            content = root
        text = re.sub(r"\s+", " ", " ".join(content.itertext())).strip()
        cap = _bounded(max_chars, 20000, 50000)
        return {
            "pmcid": normalized,
            "characters": len(text),
            "full_text": text[:cap],
            "truncated": len(text) > cap,
        }
    return _respond(run)


if __name__ == "__main__":
    mcp.run()
