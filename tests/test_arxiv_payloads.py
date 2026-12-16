"""Payload and fidelity contract for the 5 arXiv tools.

Covers the Atom projection, the query-string construction each tool owns, the markdown
renderer with its 12k truncation, the local category table, and the shared failure envelope.
Run: python -m unittest tests.test_arxiv_payloads -v   (vendored CPython 3.12)
"""
import unittest

from tests import http_fakes  # noqa: F401  (sets deterministic env before backend import)
from tests.http_fakes import FakeResponse, call_json, call_tool, http_error

import arxiv_mcp_server as arxiv


ENTRY = """
  <entry>
    <id>http://arxiv.org/abs/2301.00001v1</id>
    <updated>2023-01-02T00:00:00Z</updated>
    <published>2023-01-01T00:00:00Z</published>
    <title>  A   Test
    Paper  </title>
    <summary>  Line one
    line two.  </summary>
    <author><name>Ada Lovelace</name></author>
    <author><name>Alan Turing</name></author>
    <author><name>Grace Hopper</name></author>
    <author><name>John Backus</name></author>
    <arxiv:doi>10.1234/5678</arxiv:doi>
    <arxiv:comment>10 pages, 5 figures</arxiv:comment>
    <arxiv:journal_ref>Journal of Testing 1(2)</arxiv:journal_ref>
    <link href="http://arxiv.org/abs/2301.00001v1" rel="alternate" type="text/html"/>
    <link title="pdf" href="http://arxiv.org/pdf/2301.00001v1" rel="related" type="application/pdf"/>
    <arxiv:primary_category term="cs.AI" scheme="http://arxiv.org/schemas/atom"/>
    <category term="cs.AI" scheme="http://arxiv.org/schemas/atom" label="Artificial Intelligence"/>
    <category term="cs.LG" scheme="http://arxiv.org/schemas/atom"/>
  </entry>
"""

FEED = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<feed xmlns="http://www.w3.org/2005/Atom"'
    ' xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"'
    ' xmlns:arxiv="http://arxiv.org/schemas/atom">\n'
    "  <opensearch:totalResults>5</opensearch:totalResults>\n"
    "  <opensearch:startIndex>0</opensearch:startIndex>\n"
    "  <opensearch:itemsPerPage>2</opensearch:itemsPerPage>\n"
    + ENTRY
    + "</feed>\n"
)

PAPER = {
    "id": "http://arxiv.org/abs/2301.00001v1",
    "arxivId": "2301.00001",
    "title": "A Test Paper",
    "summary": "Line one line two.",
    "authors": [{"name": "Ada Lovelace"}, {"name": "Alan Turing"},
                {"name": "Grace Hopper"}, {"name": "John Backus"}],
    "categories": [
        {"term": "cs.AI", "scheme": "http://arxiv.org/schemas/atom", "label": "Artificial Intelligence"},
        {"term": "cs.LG", "scheme": "http://arxiv.org/schemas/atom", "label": None},
    ],
    "primaryCategory": {"term": "cs.AI", "scheme": "http://arxiv.org/schemas/atom"},
    "published": "2023-01-01T00:00:00Z",
    "updated": "2023-01-02T00:00:00Z",
    "links": [
        {"href": "http://arxiv.org/abs/2301.00001v1", "rel": "alternate",
         "type": "text/html", "title": None},
        {"href": "http://arxiv.org/pdf/2301.00001v1", "rel": "related",
         "type": "application/pdf", "title": "pdf"},
    ],
    "pdfUrl": "http://arxiv.org/pdf/2301.00001v1",
    "doi": "10.1234/5678",
    "journalRef": "Journal of Testing 1(2)",
    "comment": "10 pages, 5 figures",
}

EMPTY_FEED = (
    '<feed xmlns="http://www.w3.org/2005/Atom"'
    ' xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">\n'
    "  <opensearch:totalResults>0</opensearch:totalResults>\n"
    "</feed>\n"
)

SEARCH_KEYS = {"totalResults", "startIndex", "itemsPerPage", "papers"}


class SearchPayload(unittest.TestCase):
    def test_search_json_payload_keys(self):
        payload, calls = call_json([FakeResponse(FEED)], arxiv.search_papers, "x",
                                   response_format="json")
        self.assertEqual(set(payload), SEARCH_KEYS)
        self.assertEqual(payload["totalResults"], 5)
        self.assertEqual(payload["startIndex"], 0)
        self.assertEqual(payload["itemsPerPage"], 2)
        self.assertEqual(len(calls), 1)

    def test_paper_projection_matches_the_atom_entry(self):
        payload, _ = call_json([FakeResponse(FEED)], arxiv.search_papers, "x",
                               response_format="json")
        self.assertEqual(payload["papers"][0], PAPER)

    def test_arxiv_id_drops_the_version_suffix(self):
        feed = FEED.replace("2301.00001v1", "2301.00001v7")
        payload, _ = call_json([FakeResponse(feed)], arxiv.search_papers, "x",
                               response_format="json")
        self.assertEqual(payload["papers"][0]["arxivId"], "2301.00001")

    def test_get_paper_json_payload_keys(self):
        payload, calls = call_json([FakeResponse(FEED)], arxiv.get_paper, ["2301.00001"],
                                   response_format="json")
        self.assertEqual(set(payload), {"papers"})
        self.assertEqual(payload["papers"][0], PAPER)
        self.assertIn("id_list=2301.00001", calls[0]["url"])
        self.assertIn("max_results=1", calls[0]["url"])

    def test_get_paper_rejects_out_of_range_id_counts_without_a_request(self):
        for ids in ([], [f"id{i}" for i in range(21)]):
            with self.subTest(count=len(ids)):
                payload, calls = call_json([FakeResponse(FEED)], arxiv.get_paper, ids,
                                           response_format="json")
                self.assertEqual(set(payload), {"error"})
                self.assertEqual(calls, [])

    def test_atom_accept_header_is_sent(self):
        _, calls = call_tool([FakeResponse(FEED)], arxiv.search_papers, "x",
                             response_format="json")
        self.assertEqual(calls[0]["headers"]["Accept"], "application/atom+xml")


class QueryConstruction(unittest.TestCase):
    def _url(self, fn, *args, **kwargs):
        _, calls = call_tool([FakeResponse(FEED)], fn, *args, response_format="json", **kwargs)
        return calls[0]["url"]

    def test_search_papers_sends_every_query_parameter(self):
        url = self._url(arxiv.search_papers, "all:transformer", limit=5, offset=10,
                        sort_by="submittedDate", sort_order="ascending")
        for fragment in ("search_query=all%3Atransformer", "start=10", "max_results=5",
                         "sortBy=submittedDate", "sortOrder=ascending"):
            self.assertIn(fragment, url)

    def test_search_by_author_uses_the_au_field(self):
        self.assertIn("search_query=au%3AHinton", self._url(arxiv.search_by_author, "Hinton"))

    def test_search_by_category_defaults_to_submitted_date(self):
        url = self._url(arxiv.search_by_category, "cs.AI")
        self.assertIn("search_query=cat%3Acs.AI", url)
        self.assertIn("sortBy=submittedDate", url)

    def test_search_by_category_appends_an_all_filter(self):
        url = self._url(arxiv.search_by_category, "cs.AI", query="graph")
        self.assertIn("search_query=cat%3Acs.AI+AND+all%3Agraph", url)

    def test_pagination_is_bounded(self):
        url = self._url(arxiv.search_papers, "x", limit=5000, offset=-3)
        self.assertIn("max_results=100", url)
        self.assertIn("start=0", url)


class MarkdownRendering(unittest.TestCase):
    def test_list_markdown_reports_totals_and_the_continuation_hint(self):
        text, _ = call_tool([FakeResponse(FEED)], arxiv.search_papers, "x")
        self.assertIn("# arXiv Search Results", text)
        self.assertIn("Showing 1 of 5 results (offset: 0)", text)
        self.assertIn("4 more results available. Use `offset=1` to continue.", text)
        self.assertIn("### 1. A Test Paper", text)
        self.assertIn("Ada Lovelace, Alan Turing, Grace Hopper et al.", text)
        self.assertIn("> Line one line two.", text)

    def test_get_paper_markdown_includes_the_full_record(self):
        text, _ = call_tool([FakeResponse(FEED)], arxiv.get_paper, ["2301.00001"])
        self.assertIn("## A Test Paper", text)
        self.assertIn("**arXiv ID**: [2301.00001](https://arxiv.org/abs/2301.00001)", text)
        self.assertIn("**Updated**: 2023-01-02", text)
        self.assertIn("**Categories**: cs.AI (Artificial Intelligence), cs.LG (Machine Learning)", text)
        self.assertIn("**DOI**: 10.1234/5678", text)
        self.assertIn("**PDF**: http://arxiv.org/pdf/2301.00001v1", text)
        self.assertIn("### Abstract", text)

    def test_get_paper_with_no_entries_says_so(self):
        text, _ = call_tool([FakeResponse(EMPTY_FEED)], arxiv.get_paper, ["0000.00000"])
        self.assertEqual(text, "No papers found for the given IDs.")

    def test_markdown_is_truncated_at_12k_characters(self):
        feed = FEED.replace("Line one\n    line two.", "x" * 20000)
        text, _ = call_tool([FakeResponse(feed)], arxiv.get_paper, ["2301.00001"])
        self.assertEqual(len(text), arxiv.TRUNCATION_LIMIT + len(arxiv.TRUNCATION_NOTICE))
        self.assertTrue(text.endswith(arxiv.TRUNCATION_NOTICE))

    def test_json_mode_is_not_truncated(self):
        feed = FEED.replace("Line one\n    line two.", "x" * 20000)
        payload, _ = call_json([FakeResponse(feed)], arxiv.get_paper, ["2301.00001"],
                               response_format="json")
        self.assertEqual(len(payload["papers"][0]["summary"]), 20000)


class LocalCategoryTable(unittest.TestCase):
    def test_list_categories_is_offline_and_complete(self):
        text, calls = call_tool([], arxiv.list_categories)
        self.assertEqual(calls, [])
        for code in arxiv.CATEGORIES:
            self.assertIn(f"- **{code}**", text)
        self.assertEqual(len(arxiv.CATEGORIES), 28)
        for group in ("## CS", "## MATH", "## STAT", "## PHYSICS", "## QUANT-PH",
                      "## HEP-TH", "## Q-BIO", "## ECON"):
            self.assertIn(group, text)

    def test_no_pagination_means_the_whole_table_is_returned(self):
        text, _ = call_tool([], arxiv.list_categories)
        self.assertNotIn("truncated", text)
        self.assertIn("- **econ.GN**", text)


class FailureEnvelope(unittest.TestCase):
    def test_http_failure_envelope_in_both_modes(self):
        for kwargs in ({}, {"response_format": "json"}):
            with self.subTest(mode=kwargs):
                payload, _ = call_json([http_error(404, "not found detail")],
                                       arxiv.search_papers, "x", **kwargs)
                self.assertEqual(set(payload), {"error", "status", "url", "retryable"})
                self.assertEqual(payload["status"], 404)
                self.assertIs(payload["retryable"], False)
                self.assertIn("not found detail", payload["error"])

    def test_retryable_status_is_reported_after_a_bounded_retry(self):
        payload, calls = call_json([http_error(503, "unavailable")], arxiv.search_papers, "x",
                                   response_format="json")
        self.assertEqual(payload["status"], 503)
        self.assertIs(payload["retryable"], True)
        self.assertEqual(len(calls), 3)

    def test_network_failure_has_no_status(self):
        payload, _ = call_json([http_fakes.network_error("timed out")], arxiv.get_paper, ["x"],
                               response_format="json")
        self.assertIsNone(payload["status"])
        self.assertIs(payload["retryable"], True)
        self.assertIn("Network error", payload["error"])

    def test_feed_with_a_doctype_is_refused(self):
        evil = '<!DOCTYPE feed [<!ENTITY a "aa"><!ENTITY b "&a;&a;">]><feed>&b;</feed>'
        payload, _ = call_json([FakeResponse(evil)], arxiv.search_papers, "x",
                               response_format="json")
        self.assertEqual(set(payload), {"error"})
        self.assertIn("DOCTYPE", payload["error"])

    def test_malformed_xml_is_an_error_not_a_crash(self):
        payload, _ = call_json([FakeResponse("<feed><entry>")], arxiv.search_papers, "x",
                               response_format="json")
        self.assertEqual(set(payload), {"error"})


if __name__ == "__main__":
    unittest.main()
