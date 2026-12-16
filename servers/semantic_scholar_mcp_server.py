#!/usr/bin/env python3
"""Semantic Scholar adapter: paper search and lookup, citation edges, authors and recommendations.

Ports @xbghc/semanticscholar-mcp 1.0.1 (MIT). Node rendered Chinese markdown; every backend in this
release returns one JSON string, so the rendering is dropped and the pagination it described is
carried on the payload as total / offset / nextOffset. academic_http owns retry, the 2s (keyed) /
5s (anonymous) request spacing, the deadline and redaction; this adapter owns field projection, the
truthy-gated query parameters and the batch null filter.
"""

import os
import urllib.parse

from academic_common import _respond
from academic_http import RetryPolicy, fetch_json
from mcp.server.fastmcp import FastMCP


mcp = FastMCP("semantic_scholar", log_level="ERROR")

BASE_URL = "https://api.semanticscholar.org"
# Node: five retries after the first attempt, 1000*2^n, no jitter and no cap.
RETRY = RetryPolicy(attempts=6)

DEFAULT_PAPER_FIELDS = ("paperId", "title", "abstract", "year", "authors", "citationCount",
                        "url", "openAccessPdf")
DEFAULT_AUTHOR_FIELDS = ("authorId", "name", "affiliations", "paperCount", "citationCount",
                         "hIndex")
DEFAULT_CITATION_FIELDS = ("paperId", "title", "year", "authors", "citationCount")

# get_paper / get_author widen the defaults; `abstract` appears twice, as it did in Node.
GET_PAPER_FIELDS = DEFAULT_PAPER_FIELDS + ("abstract", "venue", "referenceCount")
GET_AUTHOR_FIELDS = DEFAULT_AUTHOR_FIELDS + ("homepage", "url")

SEARCH_LIMIT_CAP = 100
AUTHOR_SEARCH_LIMIT_CAP = 1000
EDGE_LIMIT_CAP = 1000
AUTHOR_PAPERS_LIMIT_CAP = 1000
RECOMMENDATION_LIMIT_CAP = 500
BATCH_ID_CAP = 500


def _headers():
    headers = {"Content-Type": "application/json"}
    key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
    if key:
        headers["x-api-key"] = key
    return headers


def _fields(fields, default):
    return ",".join(fields if fields else default)


def _query(pairs):
    # Node appended a parameter only when it was truthy, so offset=0, limit=0, minCitationCount=0
    # and openAccessPdf=false never reached upstream.
    return urllib.parse.urlencode([(name, str(value)) for name, value in pairs if value])


def _url(path, pairs=()):
    query = _query(pairs)
    return f"{BASE_URL}{path}?{query}" if query else f"{BASE_URL}{path}"


def _quoted(value):
    # encodeURIComponent leaves !~*'() unescaped.
    return urllib.parse.quote(value, safe="!~*'()")


def _cap(value, maximum, name):
    if value > maximum:
        raise ValueError(f"{name} must not exceed {maximum}")


def _page(result, offset):
    payload = {"total": result.get("total"), "offset": result.get("offset", offset),
               "data": result.get("data") or []}
    if result.get("next") is not None:
        payload["nextOffset"] = result["next"]
    return payload


# --- Tools ----------------------------------------------------------------------------------
@mcp.tool()
def search_papers(
    query: str,
    year: str | None = None,
    fields_of_study: list[str] | None = None,
    min_citation_count: int | None = None,
    open_access_pdf: bool | None = None,
    limit: int = 10,
    offset: int = 0,
) -> str:
    """Search Semantic Scholar by keyword, optionally narrowed by year ("2020-2024" or "2023"),
    fields of study, a minimum citation count and open-access-PDF availability. Returns total (the
    full match count), offset, the page in data and nextOffset while more remain; each paper
    carries paperId, title, abstract, year, authors, citationCount, url and openAccessPdf. limit is
    capped at 100."""
    def run():
        _cap(limit, SEARCH_LIMIT_CAP, "limit")
        url = _url("/graph/v1/paper/search", [
            ("query", query),
            ("fields", _fields(None, DEFAULT_PAPER_FIELDS)),
            ("year", year),
            ("openAccessPdf", "true" if open_access_pdf else None),
            ("minCitationCount", min_citation_count),
            ("fieldsOfStudy", ",".join(fields_of_study) if fields_of_study else None),
            ("limit", limit),
            ("offset", offset),
        ])
        return _page(fetch_json(url, headers=_headers(), retry=RETRY), offset)
    return _respond(run)


@mcp.tool()
def get_paper(paper_id: str, fields: list[str] | None = None) -> str:
    """Resolve one paper by Semantic Scholar ID or a prefixed identifier — DOI:…, ARXIV:…,
    PMID:…, CorpusId:…. Returns the upstream record unchanged; by default it adds venue,
    referenceCount and abstract to the search field set. Pass fields to project a different set;
    an empty list falls back to the search defaults."""
    def run():
        default = GET_PAPER_FIELDS if fields is None else DEFAULT_PAPER_FIELDS
        url = _url(f"/graph/v1/paper/{_quoted(paper_id)}",
                   [("fields", _fields(fields, default))])
        return fetch_json(url, headers=_headers(), retry=RETRY)
    return _respond(run)


@mcp.tool()
def get_paper_citations(paper_id: str, limit: int = 20, offset: int = 0) -> str:
    """Return the papers that cite this one, in upstream order. Each entry keeps its citingPaper
    projection (paperId, title, year, authors, citationCount). Paged by offset and limit (capped at
    1000); nextOffset is present while more remain. Upstream reports no total for this edge."""
    def run():
        _cap(limit, EDGE_LIMIT_CAP, "limit")
        fields = ",".join(f"citingPaper.{name}" for name in DEFAULT_CITATION_FIELDS)
        url = _url(f"/graph/v1/paper/{_quoted(paper_id)}/citations",
                   [("fields", fields), ("limit", limit), ("offset", offset)])
        return _page(fetch_json(url, headers=_headers(), retry=RETRY), offset)
    return _respond(run)


@mcp.tool()
def get_paper_references(paper_id: str, limit: int = 20, offset: int = 0) -> str:
    """Return the papers this one cites, in upstream order. Each entry keeps its citedPaper
    projection (paperId, title, year, authors, citationCount). Paged by offset and limit (capped at
    1000); nextOffset is present while more remain. Upstream reports no total for this edge."""
    def run():
        _cap(limit, EDGE_LIMIT_CAP, "limit")
        fields = ",".join(f"citedPaper.{name}" for name in DEFAULT_CITATION_FIELDS)
        url = _url(f"/graph/v1/paper/{_quoted(paper_id)}/references",
                   [("fields", fields), ("limit", limit), ("offset", offset)])
        return _page(fetch_json(url, headers=_headers(), retry=RETRY), offset)
    return _respond(run)


@mcp.tool()
def batch_get_papers(paper_ids: list[str], fields: list[str] | None = None) -> str:
    """Resolve up to 500 paper IDs in one POST. Upstream answers with a positional array that holds
    null for an ID it cannot resolve, so requested counts the input, returned counts the resolved
    records and data holds only those, still in input order."""
    def run():
        if len(paper_ids) > BATCH_ID_CAP:
            raise ValueError(f"paper_ids must not exceed {BATCH_ID_CAP} IDs")
        url = _url("/graph/v1/paper/batch", [("fields", _fields(fields, DEFAULT_PAPER_FIELDS))])
        papers = fetch_json(url, headers=_headers(), retry=RETRY, method="POST",
                            body={"ids": paper_ids}, idempotent=True)
        resolved = [paper for paper in papers if paper is not None]
        return {"requested": len(paper_ids), "returned": len(resolved), "data": resolved}
    return _respond(run)


@mcp.tool()
def search_authors(query: str, limit: int = 10, offset: int = 0) -> str:
    """Search authors by name. Returns total, offset, the page in data (authorId, name,
    affiliations, paperCount, citationCount, hIndex) and nextOffset while more remain. limit is
    capped at 1000."""
    def run():
        _cap(limit, AUTHOR_SEARCH_LIMIT_CAP, "limit")
        url = _url("/graph/v1/author/search", [
            ("query", query),
            ("fields", _fields(None, DEFAULT_AUTHOR_FIELDS)),
            ("limit", limit),
            ("offset", offset),
        ])
        return _page(fetch_json(url, headers=_headers(), retry=RETRY), offset)
    return _respond(run)


@mcp.tool()
def get_author(author_id: str, fields: list[str] | None = None) -> str:
    """Resolve one author by Semantic Scholar author ID. Returns the upstream record unchanged; by
    default it adds homepage and url to the search field set. Pass fields to project a different
    set; an empty list falls back to the search defaults."""
    def run():
        default = GET_AUTHOR_FIELDS if fields is None else DEFAULT_AUTHOR_FIELDS
        url = _url(f"/graph/v1/author/{_quoted(author_id)}",
                   [("fields", _fields(fields, default))])
        return fetch_json(url, headers=_headers(), retry=RETRY)
    return _respond(run)


@mcp.tool()
def get_author_papers(author_id: str, limit: int = 20, offset: int = 0) -> str:
    """Return one page of an author's papers (paperId, title, abstract, year, authors,
    citationCount, url, openAccessPdf). Paged by offset and limit (capped at 1000); nextOffset is
    present while more remain."""
    def run():
        _cap(limit, AUTHOR_PAPERS_LIMIT_CAP, "limit")
        url = _url(f"/graph/v1/author/{_quoted(author_id)}/papers", [
            ("fields", _fields(None, DEFAULT_PAPER_FIELDS)),
            ("limit", limit),
            ("offset", offset),
        ])
        return _page(fetch_json(url, headers=_headers(), retry=RETRY), offset)
    return _respond(run)


@mcp.tool()
def get_recommendations(
    positive_paper_ids: list[str],
    negative_paper_ids: list[str] | None = None,
    limit: int = 10,
) -> str:
    """Recommend papers similar to positive_paper_ids and unlike negative_paper_ids; both accept any
    paper ID form. One POST with no paging: data holds up to limit papers (capped at 500) carrying
    the search field set."""
    def run():
        _cap(limit, RECOMMENDATION_LIMIT_CAP, "limit")
        url = _url("/recommendations/v1/papers", [
            ("fields", _fields(None, DEFAULT_PAPER_FIELDS)),
            ("limit", limit),
        ])
        result = fetch_json(url, headers=_headers(), retry=RETRY, method="POST",
                            body={"positivePaperIds": positive_paper_ids,
                                  "negativePaperIds": negative_paper_ids or []},
                            idempotent=True)
        return {"data": result.get("recommendedPapers") or []}
    return _respond(run)


if __name__ == "__main__":
    mcp.run()
