#!/usr/bin/env python3
"""arXiv adapter: Atom query API plus a local subject-category table.

Ports @fre4x/arxiv 1.1.29. Upstream returns Atom XML, so this adapter owns XML parsing and
markdown rendering while academic_http keeps every HTTP policy. Node returned markdown by
default and exposed the same `response_format` switch, so both are preserved here; JSON mode
is not truncated because cutting a JSON document would make it unparseable.
"""

import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Literal

from academic_common import _bounded, _respond
from academic_http import HttpError, begin_call, fetch, scrub_error
from mcp.server.fastmcp import FastMCP


mcp = FastMCP("arxiv", log_level="ERROR")

BASE_URL = "https://export.arxiv.org/api/query"
ATOM = "{http://www.w3.org/2005/Atom}"
OPENSEARCH = "{http://a9.com/-/spec/opensearch/1.1/}"
ARXIV = "{http://arxiv.org/schemas/atom}"

TRUNCATION_LIMIT = 12000
TRUNCATION_NOTICE = (
    "\n\n_...response truncated to fit context window. Use pagination to retrieve more results._"
)

# The subset the Node package shipped; arXiv itself has far more codes, but an agent that
# needs one outside this table can still pass it to search_by_category.
CATEGORIES = {
    "cs.AI": "Artificial Intelligence",
    "cs.CL": "Computation and Language (NLP)",
    "cs.CV": "Computer Vision and Pattern Recognition",
    "cs.CR": "Cryptography and Security",
    "cs.DC": "Distributed, Parallel, and Cluster Computing",
    "cs.DB": "Databases",
    "cs.DS": "Data Structures and Algorithms",
    "cs.IR": "Information Retrieval",
    "cs.LG": "Machine Learning",
    "cs.NE": "Neural and Evolutionary Computing",
    "cs.PL": "Programming Languages",
    "cs.RO": "Robotics",
    "cs.SE": "Software Engineering",
    "cs.SY": "Systems and Control",
    "math.ST": "Statistics Theory",
    "math.PR": "Probability",
    "math.CO": "Combinatorics",
    "math.OC": "Optimization and Control",
    "stat.ML": "Machine Learning (Statistics)",
    "stat.AP": "Applications",
    "stat.CO": "Computation",
    "physics.comp-ph": "Computational Physics",
    "quant-ph": "Quantum Physics",
    "hep-th": "High Energy Physics (Theory)",
    "q-bio.NC": "Neurons and Cognition",
    "q-bio.QM": "Quantitative Methods",
    "econ.ML": "Econometrics (ML)",
    "econ.GN": "General Economics",
}

SortBy = Literal["relevance", "lastUpdatedDate", "submittedDate"]
SortOrder = Literal["ascending", "descending"]
ResponseFormat = Literal["markdown", "json"]


def _field(entry, tag):
    child = entry.find(ATOM + tag)
    return (child.text or "") if child is not None else ""


def _optional(entry, tag):
    child = entry.find(ARXIV + tag)
    return None if child is None else (child.text or "")


def _collapse(text):
    return re.sub(r"\s+", " ", text).strip()


def _attribute(node, name):
    return node.get(name) or ""


def _optional_attribute(node, name):
    return node.get(name)


def _paper(entry):
    links = [
        {
            "href": _attribute(link, "href"),
            "rel": _optional_attribute(link, "rel"),
            "type": _optional_attribute(link, "type"),
            "title": _optional_attribute(link, "title"),
        }
        for link in entry.findall(ATOM + "link")
    ]
    pdf = next((l for l in links if l["title"] == "pdf" or l["type"] == "application/pdf"), None)
    primary = entry.find(ARXIV + "primary_category")
    full_id = _field(entry, "id")
    # Node's extractArxivId: everything after `abs/` up to the first `v`, which drops the
    # version suffix. Kept verbatim because callers see it in markdown links.
    match = re.search(r"abs/([^v]+)", full_id)
    return {
        "id": full_id,
        "arxivId": match.group(1) if match else full_id,
        "title": _collapse(_field(entry, "title")),
        "summary": _collapse(_field(entry, "summary")),
        "authors": [{"name": _field(author, "name")} for author in entry.findall(ATOM + "author")],
        "categories": [
            {
                "term": _attribute(category, "term"),
                "scheme": _optional_attribute(category, "scheme"),
                "label": _optional_attribute(category, "label"),
            }
            for category in entry.findall(ATOM + "category")
        ],
        "primaryCategory": None if primary is None else {
            "term": _attribute(primary, "term"),
            "scheme": _optional_attribute(primary, "scheme"),
        },
        "published": _field(entry, "published"),
        "updated": _field(entry, "updated"),
        "links": links,
        "pdfUrl": pdf["href"] if pdf else None,
        "doi": _optional(entry, "doi"),
        "journalRef": _optional(entry, "journal_ref"),
        "comment": _optional(entry, "comment"),
    }


def _count(feed, tag):
    return int(feed.findtext(OPENSEARCH + tag, "") or "0")


class _NoDoctypeBuilder(ET.TreeBuilder):
    """The feed is untrusted upstream input; a DOCTYPE would enable entity expansion."""

    def doctype(self, name, pubid, system):
        raise ValueError(f"arXiv feed declared a DOCTYPE ({name}); refusing to parse it")


def _parse_feed(body):
    feed = ET.fromstring(body, parser=ET.XMLParser(target=_NoDoctypeBuilder()))
    return {
        "totalResults": _count(feed, "totalResults"),
        "startIndex": _count(feed, "startIndex"),
        "itemsPerPage": _count(feed, "itemsPerPage"),
        "papers": [_paper(entry) for entry in feed.findall(ATOM + "entry")],
    }


def _truncate(text):
    if len(text) <= TRUNCATION_LIMIT:
        return text
    return text[:TRUNCATION_LIMIT] + TRUNCATION_NOTICE


def _date(value):
    return value.split("T")[0]


def _paper_markdown(paper):
    lines = [
        f"## {paper['title']}",
        f"**arXiv ID**: [{paper['arxivId']}](https://arxiv.org/abs/{paper['arxivId']})",
        f"**Authors**: {', '.join(a['name'] for a in paper['authors'])}",
        f"**Published**: {_date(paper['published'])}",
    ]
    if paper["updated"] != paper["published"]:
        lines.append(f"**Updated**: {_date(paper['updated'])}")
    categories = []
    for category in paper["categories"]:
        label = CATEGORIES.get(category["term"])
        categories.append(f"{category['term']} ({label})" if label else category["term"])
    lines.append(f"**Categories**: {', '.join(categories)}")
    if paper["doi"]:
        lines.append(f"**DOI**: {paper['doi']}")
    if paper["journalRef"]:
        lines.append(f"**Journal**: {paper['journalRef']}")
    if paper["pdfUrl"]:
        lines.append(f"**PDF**: {paper['pdfUrl']}")
    if paper["comment"]:
        lines.append(f"**Comment**: {paper['comment']}")
    lines.append(f"\n### Abstract\n\n{paper['summary']}")
    return "\n".join(lines)


def _list_markdown(papers, total, start):
    lines = ["# arXiv Search Results\n", f"Showing {len(papers)} of {total} results (offset: {start})\n"]
    for index, paper in enumerate(papers):
        authors = [a["name"] for a in paper["authors"][:3]]
        suffix = " et al." if len(paper["authors"]) > 3 else ""
        category = (paper["primaryCategory"] or {}).get("term")
        if not category:
            category = paper["categories"][0]["term"] if paper["categories"] else "N/A"
        summary = paper["summary"][:300] + ("..." if len(paper["summary"]) > 300 else "")
        lines.append(f"### {index + 1 + start}. {paper['title']}")
        lines.append(
            f"**arXiv**: [{paper['arxivId']}](https://arxiv.org/abs/{paper['arxivId']})"
            f" | **Authors**: {', '.join(authors)}{suffix}"
        )
        lines.append(f"**Published**: {_date(paper['published'])} | **Category**: {category}")
        lines.append(f"> {summary}")
        lines.append("")
    if total > start + len(papers):
        remaining = total - start - len(papers)
        lines.append(
            f"*{remaining} more results available. Use `offset={start + len(papers)}` to continue.*"
        )
    return "\n".join(lines)


def _respond_text(callback):
    """_respond's envelope for markdown mode, whose success value is plain text."""
    begin_call()
    try:
        return callback()
    except HttpError as exc:
        return json.dumps({"error": str(exc), "status": exc.status, "url": exc.url,
                           "retryable": exc.retryable}, ensure_ascii=False, indent=2)
    except Exception as exc:
        return json.dumps({"error": scrub_error(exc)}, ensure_ascii=False, indent=2)


def _render(result, response_format, render_markdown):
    if response_format == "json":
        return _respond(lambda: result)
    return _respond_text(lambda: _truncate(render_markdown()))


def _search(query, limit, offset, sort_by, sort_order):
    params = urllib.parse.urlencode({
        "search_query": query,
        "start": max(0, offset),
        "max_results": _bounded(limit, 20, 100),
        "sortBy": sort_by,
        "sortOrder": sort_order,
    })
    return _parse_feed(fetch(BASE_URL + "?" + params, headers={"Accept": "application/atom+xml"}))


@mcp.tool()
def search_papers(
    query: str,
    limit: int = 20,
    offset: int = 0,
    sort_by: SortBy = "relevance",
    sort_order: SortOrder = "descending",
    response_format: ResponseFormat = "markdown",
) -> str:
    """Search arXiv for academic papers using a query."""
    def run():
        return _search(query, limit, offset, sort_by, sort_order)

    def markdown():
        result = run()
        return _list_markdown(result["papers"], result["totalResults"], result["startIndex"])

    if response_format == "json":
        return _respond(run)
    return _respond_text(lambda: _truncate(markdown()))


@mcp.tool()
def get_paper(ids: list[str], response_format: ResponseFormat = "markdown") -> str:
    """Retrieve full details for one or more arXiv papers by ID."""
    def run():
        if not 1 <= len(ids) <= 20:
            raise ValueError("ids must contain between 1 and 20 arXiv IDs")
        params = urllib.parse.urlencode({"id_list": ",".join(ids), "max_results": len(ids)})
        body = fetch(BASE_URL + "?" + params, headers={"Accept": "application/atom+xml"})
        return {"papers": _parse_feed(body)["papers"]}

    if response_format == "json":
        return _respond(run)

    def markdown():
        papers = run()["papers"]
        if not papers:
            return "No papers found for the given IDs."
        return _truncate("\n\n---\n\n".join(_paper_markdown(p) for p in papers))

    return _respond_text(markdown)


@mcp.tool()
def search_by_author(
    author: str,
    limit: int = 20,
    offset: int = 0,
    sort_by: SortBy = "relevance",
    sort_order: SortOrder = "descending",
    response_format: ResponseFormat = "markdown",
) -> str:
    """Search arXiv for papers by a specific author name."""
    return search_papers(f"au:{author}", limit, offset, sort_by, sort_order, response_format)


@mcp.tool()
def search_by_category(
    category: str,
    query: str = "",
    limit: int = 20,
    offset: int = 0,
    sort_by: SortBy = "submittedDate",
    sort_order: SortOrder = "descending",
    response_format: ResponseFormat = "markdown",
) -> str:
    """Browse or search papers within a specific arXiv subject category."""
    parts = [f"cat:{category}"]
    if query:
        parts.append(f"AND all:{query}")
    return search_papers(" ".join(parts), limit, offset, sort_by, sort_order, response_format)


@mcp.tool()
def list_categories() -> str:
    """List the commonly used arXiv subject categories with their descriptions."""
    def run():
        lines = ["# arXiv Subject Categories\n"]
        current = ""
        for code, label in CATEGORIES.items():
            group = code.split(".")[0]
            if group != current:
                lines.append(f"\n## {group.upper()}\n")
                current = group
            lines.append(f"- **{code}** — {label}")
        return _truncate("\n".join(lines))

    return _respond_text(run)


if __name__ == "__main__":
    mcp.run()
