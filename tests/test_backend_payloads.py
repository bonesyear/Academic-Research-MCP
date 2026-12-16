"""Payload contract for all 17 Python-backend tools: success shapes unchanged, one failure envelope.

Covers the seam the characterization suite does not: what each tool RETURNS to the agent,
including the three OpenAlex tools that used to swallow upstream failure into empty results.
Run: python -m unittest discover -s tests -t . -v   (vendored CPython 3.12)
"""
import unittest
from unittest import mock

from tests import http_fakes  # noqa: F401  (sets deterministic env before backend import)
from tests.http_fakes import FakeResponse, call_json, http_error

import core_mcp_server as core
import datacite_mcp_server as datacite
import europepmc_mcp_server as europepmc
import opencitations_mcp_server as opencitations
import unpaywall_mcp_server as unpaywall
import openaire_mcp_server as openaire
import openalex_mcp_server as openalex

WORK = {
    "id": "https://openalex.org/W1", "doi": "https://doi.org/10.1/x", "display_name": "T",
    "publication_date": "2020-01-01", "publication_year": 2020, "type": "article",
    "cited_by_count": 5, "referenced_works_count": 2, "biblio": {"volume": "1"},
    "open_access": {"is_oa": True},
    "primary_location": {"source": {"display_name": "S"}, "landing_page_url": "https://l",
                         "pdf_url": "https://p", "license": "cc-by", "version": "publishedVersion"},
    "authorships": [{"author": {"id": "https://openalex.org/A1", "display_name": "A"}}],
    "abstract_inverted_index": {"Hello": [0]},
}
SUMMARY_KEYS = {
    "id", "doi", "title", "publication_date", "publication_year", "type", "cited_by_count",
    "referenced_works_count", "biblio", "open_access", "source", "landing_page_url", "pdf_url",
    "license", "version", "authors", "author_count", "authors_truncated", "has_abstract",
}
DATACITE_ATTRS = {
    "doi": "10.1/x", "titles": [{"title": "T"}], "creators": [{"name": "A"}], "publisher": "P",
    "publicationYear": 2020, "types": {"resourceTypeGeneral": "Dataset"},
    "descriptions": [{"description": "d"}], "url": "https://u", "contentUrl": [],
    "rightsList": [], "citationCount": 1, "downloadCount": 2,
}
DATACITE_ITEM_KEYS = {
    "doi", "titles", "creators", "publisher", "publication_year", "types", "description",
    "url", "content_url", "rights", "citation_count", "download_count",
}
OA_LOCATION = {
    "host_type": "publisher", "license": "cc-by", "version": "publishedVersion",
    "url": "https://u", "url_for_pdf": "https://p", "url_for_landing_page": "https://l",
    "repository_institution": None,
}

# (tool, call args, call kwargs, upstream body, expected top-level success keys)
TOOLS = [
    ("core_search", core.core_search, ("graph neural networks",), {},
     {"totalHits": 3, "limit": 10, "offset": 0, "results": [
         {"id": "1", "doi": "10.1/x", "title": "T", "authors": ["A"], "yearPublished": 2020,
          "documentType": "article", "abstract": "abs", "downloadUrl": "https://d",
          "sourceFulltextUrls": []}]},
     {"total_hits", "limit", "offset", "results"}),
    ("core_get_output", core.core_get_output, ("1",), {"include_full_text": True},
     {"id": "1", "doi": "10.1/x", "title": "T", "authors": ["A"], "yearPublished": 2020,
      "documentType": "article", "abstract": "abs", "downloadUrl": "https://d",
      "sourceFulltextUrls": [], "fullText": "hello world"},
     {"id", "doi", "title", "authors", "year", "document_type", "abstract", "download_url",
      "source_fulltext_urls", "full_text_available", "full_text", "full_text_truncated"}),
    ("datacite_search", datacite.datacite_search, ("climate dataset",), {},
     {"meta": {"total": 2}, "data": [{"attributes": DATACITE_ATTRS}]},
     {"total", "results"}),
    ("datacite_get_doi", datacite.datacite_get_doi, ("10.1/x",), {},
     {"data": {"attributes": DATACITE_ATTRS}}, DATACITE_ITEM_KEYS),
    ("europepmc_search", europepmc.europepmc_search, ("malaria vaccine",), {},
     {"hitCount": 1, "nextCursorMark": "c", "resultList": {"result": [
         {"id": "1", "source": "MED", "pmid": "123", "pmcid": "PMC1", "doi": "10.1/x",
          "title": "T", "authorString": "A", "pubYear": "2020", "abstractText": "abs",
          "citedByCount": 3, "isOpenAccess": "Y", "pubTypeList": {"pubType": ["Journal Article"]},
          "fullTextUrlList": {"fullTextUrl": [{"url": "https://f"}]}}]}},
     {"hit_count", "next_cursor_mark", "results"}),
    ("europepmc_get_fulltext", europepmc.europepmc_get_fulltext, ("PMC7029759",), {},
     "<article><body><p>Hello  world</p></body></article>",
     {"pmcid", "characters", "full_text", "truncated"}),
    ("opencitations_citations", opencitations.opencitations_citations, ("10.1/x",), {},
     [{"citing": "10.1/a", "cited": "10.1/x"}, {"citing": "10.1/b", "cited": "10.1/x"}],
     {"doi", "kind", "total_available", "returned", "results"}),
    ("opencitations_references", opencitations.opencitations_references, ("10.1/x",), {},
     [{"cited": "10.1/a", "citing": "10.1/x"}],
     {"doi", "kind", "total_available", "returned", "results"}),
    ("unpaywall_lookup", unpaywall.unpaywall_lookup, ("10.1/x",), {},
     {"doi": "10.1/x", "title": "T", "year": 2020, "is_oa": True, "oa_status": "gold",
      "best_oa_location": OA_LOCATION, "oa_locations": [OA_LOCATION]},
     {"doi", "title", "year", "is_open_access", "oa_status", "best_oa_location", "oa_locations"}),
    ("openaire_search", openaire.openaire_search, ("open dataset",), {},
     {"header": {"total": 1}, "results": [
         {"id": "o1", "type": "publication", "mainTitle": "T",
          "pids": [{"scheme": "doi", "value": "10.1/x"}], "authors": [{"fullName": "A"}],
          "publicationDate": "2020-01-01", "publisher": "P", "descriptions": ["d"],
          "bestAccessRight": {"label": "Open Access"}, "instances": [{"urls": ["https://u"]}],
          "projects": []}]},
     {"header", "authentication", "results"}),
    ("openalex_search_works", openalex.search_works, ("graph neural networks",), {},
     {"meta": {"count": 1}, "results": [WORK]},
     {"meta", "results", "total", "detail"}),
    ("openalex_search_authors", openalex.search_authors, ("Hinton",), {},
     {"meta": {"count": 1}, "results": [{"id": "https://openalex.org/A1", "display_name": "A"}]},
     {"meta", "results"}),
    ("openalex_search_institutions", openalex.search_institutions, ("MIT",), {},
     {"meta": {"count": 1}, "results": [{"id": "https://openalex.org/I1", "display_name": "I"}]},
     {"meta", "results"}),
    ("openalex_search_sources", openalex.search_sources, ("Nature",), {},
     {"meta": {"count": 1}, "results": [{"id": "https://openalex.org/S1", "display_name": "S"}]},
     {"meta", "results"}),
    ("openalex_get_work", openalex.get_work, ("W1",), {}, WORK, set(WORK)),
    ("openalex_get_author", openalex.get_author, ("A1",), {},
     {"id": "https://openalex.org/A1", "display_name": "A", "works_count": 3},
     {"id", "display_name", "works_count"}),
    ("openalex_get_entity", openalex.get_entity, ("sources", "S1"), {},
     {"id": "https://openalex.org/S1", "display_name": "S", "issn_l": "1234-5678"},
     {"id", "display_name", "issn_l"}),
]

RESPOND_ENVELOPE = {"error", "status", "url", "retryable"}
OPENALEX_ENVELOPE = {"source", "error", "status", "url", "retryable"}
FORMERLY_SWALLOWING = ("openalex_search_authors", "openalex_search_institutions", "openalex_search_sources")


def envelope_keys(name):
    return OPENALEX_ENVELOPE if name.startswith("openalex_") else RESPOND_ENVELOPE


class SuccessPayloadShape(unittest.TestCase):
    def test_all_17_success_payloads_keep_their_keys(self):
        self.assertEqual(len(TOOLS), 17)
        for name, fn, args, kwargs, body, keys in TOOLS:
            with self.subTest(tool=name):
                payload, calls = call_json([FakeResponse(body)], fn, *args, **kwargs)
                self.assertEqual(set(payload), keys)
                self.assertNotIn("error", payload)
                self.assertEqual(len(calls), 1)

    def test_openalex_summary_projection_unchanged(self):
        payload, _ = call_json([FakeResponse({"meta": {"count": 1}, "results": [WORK]})],
                               openalex.search_works, "x")
        self.assertEqual(set(payload["results"][0]), SUMMARY_KEYS)
        self.assertEqual(payload["detail"], "summary")
        self.assertEqual(payload["total"], 1)

    def test_openalex_full_detail_returns_raw_work(self):
        payload, _ = call_json([FakeResponse({"meta": {"count": 1}, "results": [WORK]})],
                               openalex.search_works, "x", detail="full")
        self.assertEqual(payload["results"][0], WORK)

    def test_opencitations_list_body_is_sliced_not_coerced(self):
        body = [{"citing": f"10.1/{i}"} for i in range(5)]
        payload, _ = call_json([FakeResponse(body)], opencitations.opencitations_citations,
                               "10.1/x", limit=2)
        self.assertEqual(payload["total_available"], 5)
        self.assertEqual(payload["returned"], 2)
        self.assertEqual(payload["results"], body[:2])


class FailureEnvelope(unittest.TestCase):
    def test_all_17_tools_emit_one_envelope(self):
        for name, fn, args, kwargs, _body, _keys in TOOLS:
            with self.subTest(tool=name):
                payload, _ = call_json([http_error(404, "not found detail")], fn, *args, **kwargs)
                self.assertEqual(set(payload), envelope_keys(name))
                if name.startswith("openalex_"):
                    self.assertEqual(payload["source"], "openalex")

    def test_status_retryable_and_detail_survive(self):
        for name, fn, args, kwargs, _body, _keys in TOOLS:
            with self.subTest(tool=name):
                payload, _ = call_json([http_error(404, "not found detail")], fn, *args, **kwargs)
                self.assertEqual(payload["status"], 404)
                self.assertIs(payload["retryable"], False)
                self.assertIn("not found detail", payload["error"])
                self.assertTrue(payload["url"].startswith("https://"))

    def test_retryable_status_is_reported_not_retried_forever(self):
        for name, fn, args, kwargs, _body, _keys in TOOLS:
            with self.subTest(tool=name):
                payload, calls = call_json([http_error(503, "unavailable")], fn, *args, **kwargs)
                self.assertEqual(payload["status"], 503)
                self.assertIs(payload["retryable"], True)
                self.assertEqual(len(calls), 3)  # DEFAULT_RETRY.attempts, bounded

    def test_network_failure_has_no_status(self):
        for name, fn, args, kwargs, _body, _keys in TOOLS:
            with self.subTest(tool=name):
                payload, _ = call_json([http_fakes.network_error("timed out")], fn, *args, **kwargs)
                self.assertIsNone(payload["status"])
                self.assertIs(payload["retryable"], True)
                self.assertIn("Network error", payload["error"])


class OpenAlexSwallowFix(unittest.TestCase):
    """These three used to return {'meta': {}, 'results': []} on upstream failure."""

    def test_formerly_swallowing_tools_now_surface_the_error(self):
        for name in FORMERLY_SWALLOWING:
            fn = next(t[1] for t in TOOLS if t[0] == name)
            args = next(t[2] for t in TOOLS if t[0] == name)
            with self.subTest(tool=name):
                payload, _ = call_json([http_error(500, "boom")], fn, *args)
                self.assertNotIn("results", payload)
                self.assertNotIn("meta", payload)
                self.assertEqual(payload["error"], "HTTP 500: boom")

    def test_all_seven_openalex_tools_share_one_envelope(self):
        openalex_tools = [t for t in TOOLS if t[0].startswith("openalex_")]
        self.assertEqual(len(openalex_tools), 7)
        shapes = set()
        for name, fn, args, kwargs, _body, _keys in openalex_tools:
            payload, _ = call_json([http_error(404, "nope")], fn, *args, **kwargs)
            shapes.add(tuple(sorted(payload)))
        self.assertEqual(len(shapes), 1)


class EuropePmcFullText(unittest.TestCase):
    """An empty <body> is falsy to ElementTree, so `find("body") or root` used to return the
    whole article; the parser must also refuse a DOCTYPE on this untrusted upstream XML."""

    def test_an_empty_body_is_not_replaced_by_the_whole_article(self):
        payload, _ = call_json([FakeResponse("<article><front><title>T</title></front><body/>"
                                             "</article>")],
                               europepmc.europepmc_get_fulltext, "PMC7029759")
        self.assertEqual(payload["full_text"], "")
        self.assertEqual(payload["characters"], 0)
        self.assertFalse(payload["truncated"])

    def test_a_missing_body_falls_back_to_the_whole_article(self):
        payload, _ = call_json([FakeResponse("<article><front><title>T</title></front></article>")],
                               europepmc.europepmc_get_fulltext, "PMC7029759")
        self.assertEqual(payload["full_text"], "T")

    def test_a_doctype_is_refused(self):
        body = '<!DOCTYPE article [<!ENTITY x "boom">]><article><body>&x;</body></article>'
        payload, _ = call_json([FakeResponse(body)], europepmc.europepmc_get_fulltext, "PMC7029759")
        self.assertEqual(payload, {"error": "Europe PMC full text declared a DOCTYPE (article); "
                                            "refusing to parse it"})


class NonHttpErrorsKeepPlainShape(unittest.TestCase):
    def test_validation_errors_are_not_given_a_fake_status(self):
        cases = [
            (core.core_search, ("x",), {}, {"error": "CORE_API_KEY is not configured"},
             mock.patch.object(core, "CORE_KEY", "")),
            (europepmc.europepmc_get_fulltext, ("not-a-pmcid",), {},
             {"error": "pmcid must look like PMC7029759"}, None),
            (unpaywall.unpaywall_lookup, ("10.1/x",), {},
             {"error": "ACADEMIC_CONTACT_EMAIL is not configured"},
             mock.patch.object(unpaywall, "CONTACT_EMAIL", "")),
        ]
        for fn, args, kwargs, expected, patcher in cases:
            with self.subTest(tool=fn.__name__):
                if patcher is None:
                    payload, calls = call_json([FakeResponse({})], fn, *args, **kwargs)
                else:
                    with patcher:
                        payload, calls = call_json([FakeResponse({})], fn, *args, **kwargs)
                self.assertEqual(payload, expected)
                self.assertEqual(calls, [])  # fail fast, no upstream request


if __name__ == "__main__":
    unittest.main()