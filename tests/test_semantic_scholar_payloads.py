"""Payload and fidelity contract for the 9 Semantic Scholar tools.

Lands spec quirk 10 (p-queue spacing and the 429 ladder are transport-owned, the batch null filter
stays in the adapter) plus the Node query quirks: truthy-gated parameters, the duplicated `abstract`
in get_paper's defaults, encodeURIComponent path IDs and the positional batch array.
Run: python -m unittest tests.test_semantic_scholar_payloads -v   (vendored CPython 3.12)
"""
import json
import unittest
import urllib.parse
from unittest import mock

from tests import http_fakes
from tests.http_fakes import FakeResponse, http_error

import academic_http
import semantic_scholar_mcp_server as ss


PAPER = {"paperId": "abc123", "title": "Graphene", "year": 2013, "citationCount": 42}
AUTHOR = {"authorId": "a1", "name": "Ada Lovelace", "hIndex": 9}


def call(script, fn, *args, **kwargs):
    """Like http_fakes.call_json, but keeps the Request so method and body stay observable."""
    calls = []

    def fake(req, timeout=None):
        calls.append({"url": req.full_url, "method": req.get_method(), "data": req.data,
                      "headers": {k.lower(): v for k, v in req.headers.items()}})
        item = script[min(len(calls) - 1, len(script) - 1)]
        if isinstance(item, Exception):
            http_fakes.raise_outcome(item)
        return item

    with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep") as slept:
        raw = fn(*args, **kwargs)
    return json.loads(raw), calls, slept


def query_of(calls, index=0):
    return urllib.parse.parse_qs(urllib.parse.urlparse(calls[index]["url"]).query,
                                 keep_blank_values=True)


def raw_query(calls, index=0):
    return urllib.parse.urlparse(calls[index]["url"]).query


def path_of(calls, index=0):
    return urllib.parse.urlparse(calls[index]["url"]).path


class Base(unittest.TestCase):
    def setUp(self):
        # The per-host gate is process state; without this a later test inherits an earlier wait.
        academic_http._NEXT_ALLOWED.clear()


class SearchPapers(Base):
    def test_parameter_order_and_defaults(self):
        payload, calls, _ = call([FakeResponse({"total": 1, "offset": 0, "data": [PAPER]})],
                                 ss.search_papers, "graphene")
        self.assertEqual(raw_query(calls),
                         "query=graphene&fields=paperId%2Ctitle%2Cabstract%2Cyear%2Cauthors"
                         "%2CcitationCount%2Curl%2CopenAccessPdf&limit=10")
        self.assertEqual(payload, {"total": 1, "offset": 0, "data": [PAPER]})
        self.assertNotIn("nextOffset", payload)

    def test_zero_and_false_filters_never_reach_upstream(self):
        _, calls, _ = call([FakeResponse({"data": []})], ss.search_papers, "graphene",
                           open_access_pdf=False, min_citation_count=0, limit=0, offset=0,
                           fields_of_study=[])
        query = query_of(calls)
        self.assertNotIn("openAccessPdf", query)
        self.assertNotIn("minCitationCount", query)
        self.assertNotIn("limit", query)
        self.assertNotIn("offset", query)
        self.assertNotIn("fieldsOfStudy", query)

    def test_filters_are_sent_when_truthy(self):
        _, calls, _ = call([FakeResponse({"data": []})], ss.search_papers, "graphene",
                           year="2020-2024", fields_of_study=["Computer Science", "Medicine"],
                           min_citation_count=5, open_access_pdf=True, limit=50, offset=20)
        query = query_of(calls)
        self.assertEqual(query["year"], ["2020-2024"])
        self.assertEqual(query["fieldsOfStudy"], ["Computer Science,Medicine"])
        self.assertEqual(query["minCitationCount"], ["5"])
        self.assertEqual(query["openAccessPdf"], ["true"])
        self.assertEqual(query["limit"], ["50"])
        self.assertEqual(query["offset"], ["20"])

    def test_next_offset_is_carried_when_upstream_has_more(self):
        payload, _, _ = call([FakeResponse({"total": 120, "offset": 10, "next": 20,
                                            "data": [PAPER]})],
                             ss.search_papers, "graphene", offset=10)
        self.assertEqual(payload["nextOffset"], 20)
        self.assertEqual(payload["total"], 120)

    def test_limit_cap_is_rejected_without_a_request(self):
        payload, calls, _ = call([FakeResponse({"data": []})], ss.search_papers, "graphene",
                                 limit=101)
        self.assertEqual(calls, [])
        self.assertEqual(payload, {"error": "limit must not exceed 100"})


class PaperLookup(Base):
    def test_path_id_is_encode_uri_component_encoded(self):
        _, calls, _ = call([FakeResponse(PAPER)], ss.get_paper, "DOI:10.1038/nature12373")
        self.assertEqual(path_of(calls), "/graph/v1/paper/DOI%3A10.1038%2Fnature12373")

    def test_default_fields_repeat_abstract(self):
        _, calls, _ = call([FakeResponse(PAPER)], ss.get_paper, "abc123")
        fields = query_of(calls)["fields"][0].split(",")
        self.assertEqual(fields.count("abstract"), 2)
        self.assertIn("venue", fields)
        self.assertIn("referenceCount", fields)

    def test_empty_fields_falls_back_to_the_search_defaults(self):
        _, calls, _ = call([FakeResponse(PAPER)], ss.get_paper, "abc123", fields=[])
        self.assertEqual(query_of(calls)["fields"][0].split(","), list(ss.DEFAULT_PAPER_FIELDS))

    def test_explicit_fields_are_joined_verbatim(self):
        _, calls, _ = call([FakeResponse(PAPER)], ss.get_paper, "abc123",
                           fields=["title", "externalIds"])
        self.assertEqual(query_of(calls)["fields"], ["title,externalIds"])

    def test_record_is_returned_unchanged(self):
        payload, _, _ = call([FakeResponse(PAPER)], ss.get_paper, "abc123")
        self.assertEqual(payload, PAPER)

    def test_citations_project_the_citing_paper(self):
        payload, calls, _ = call(
            [FakeResponse({"offset": 0, "data": [{"citingPaper": PAPER}]})],
            ss.get_paper_citations, "abc123", limit=5, offset=3)
        self.assertEqual(path_of(calls), "/graph/v1/paper/abc123/citations")
        self.assertEqual(query_of(calls)["fields"],
                         ["citingPaper.paperId,citingPaper.title,citingPaper.year,"
                          "citingPaper.authors,citingPaper.citationCount"])
        self.assertEqual(query_of(calls)["limit"], ["5"])
        self.assertEqual(query_of(calls)["offset"], ["3"])
        self.assertIsNone(payload["total"])
        self.assertEqual(payload["data"], [{"citingPaper": PAPER}])

    def test_references_project_the_cited_paper(self):
        _, calls, _ = call([FakeResponse({"offset": 0, "data": []})],
                           ss.get_paper_references, "abc123")
        self.assertEqual(path_of(calls), "/graph/v1/paper/abc123/references")
        self.assertTrue(query_of(calls)["fields"][0].startswith("citedPaper.paperId,"))

    def test_edge_limit_cap_is_rejected(self):
        payload, calls, _ = call([FakeResponse({"data": []})], ss.get_paper_citations, "abc123",
                                 limit=1001)
        self.assertEqual(calls, [])
        self.assertEqual(payload, {"error": "limit must not exceed 1000"})


class BatchPapers(Base):
    def test_post_shape_query_fields_and_body_ids(self):
        _, calls, _ = call([FakeResponse([PAPER])], ss.batch_get_papers, ["abc123"])
        self.assertEqual(calls[0]["method"], "POST")
        self.assertEqual(path_of(calls), "/graph/v1/paper/batch")
        self.assertEqual(query_of(calls)["fields"][0].split(","), list(ss.DEFAULT_PAPER_FIELDS))
        self.assertEqual(json.loads(calls[0]["data"]), {"ids": ["abc123"]})

    def test_nulls_are_filtered_and_counted_against_the_input(self):
        payload, _, _ = call([FakeResponse([PAPER, None, {"paperId": "c"}])],
                             ss.batch_get_papers, ["abc123", "missing", "c"])
        self.assertEqual(payload["requested"], 3)
        self.assertEqual(payload["returned"], 2)
        self.assertEqual([paper["paperId"] for paper in payload["data"]], ["abc123", "c"])

    def test_id_cap_is_rejected_without_a_request(self):
        payload, calls, _ = call([FakeResponse([])], ss.batch_get_papers, ["x"] * 501)
        self.assertEqual(calls, [])
        self.assertEqual(payload, {"error": "paper_ids must not exceed 500 IDs"})

    def test_post_is_retried_because_it_is_declared_idempotent(self):
        payload, calls, _ = call([http_error(429, "slow down"), FakeResponse([PAPER])],
                                 ss.batch_get_papers, ["abc123"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(payload["returned"], 1)


class Authors(Base):
    def test_search_authors_defaults(self):
        payload, calls, _ = call([FakeResponse({"total": 1, "offset": 0, "data": [AUTHOR]})],
                                 ss.search_authors, "ada")
        self.assertEqual(raw_query(calls),
                         "query=ada&fields=authorId%2Cname%2Caffiliations%2CpaperCount"
                         "%2CcitationCount%2ChIndex&limit=10")
        self.assertEqual(payload["data"], [AUTHOR])

    def test_get_author_widens_the_defaults(self):
        _, calls, _ = call([FakeResponse(AUTHOR)], ss.get_author, "a1")
        fields = query_of(calls)["fields"][0].split(",")
        self.assertEqual(fields, list(ss.DEFAULT_AUTHOR_FIELDS) + ["homepage", "url"])

    def test_get_author_empty_fields_falls_back(self):
        _, calls, _ = call([FakeResponse(AUTHOR)], ss.get_author, "a1", fields=[])
        self.assertEqual(query_of(calls)["fields"][0].split(","), list(ss.DEFAULT_AUTHOR_FIELDS))

    def test_author_papers_page(self):
        payload, calls, _ = call([FakeResponse({"offset": 0, "next": 20, "data": [PAPER]})],
                                 ss.get_author_papers, "a1")
        self.assertEqual(path_of(calls), "/graph/v1/author/a1/papers")
        self.assertEqual(query_of(calls)["fields"][0].split(","), list(ss.DEFAULT_PAPER_FIELDS))
        self.assertEqual(payload["nextOffset"], 20)


class Recommendations(Base):
    def test_post_body_always_carries_negative_ids(self):
        payload, calls, _ = call([FakeResponse({"recommendedPapers": [PAPER]})],
                                 ss.get_recommendations, ["abc123"])
        self.assertEqual(calls[0]["method"], "POST")
        self.assertEqual(path_of(calls), "/recommendations/v1/papers")
        self.assertEqual(json.loads(calls[0]["data"]),
                         {"positivePaperIds": ["abc123"], "negativePaperIds": []})
        self.assertEqual(payload, {"data": [PAPER]})

    def test_negative_ids_and_limit_are_forwarded(self):
        _, calls, _ = call([FakeResponse({"recommendedPapers": []})], ss.get_recommendations,
                           ["a"], ["b"], limit=25)
        self.assertEqual(json.loads(calls[0]["data"])["negativePaperIds"], ["b"])
        self.assertEqual(query_of(calls)["limit"], ["25"])

    def test_zero_limit_is_omitted_and_empty_result_is_an_empty_page(self):
        payload, calls, _ = call([FakeResponse({"recommendedPapers": []})],
                                 ss.get_recommendations, ["a"], limit=0)
        self.assertNotIn("limit", query_of(calls))
        self.assertEqual(payload, {"data": []})

    def test_limit_cap_is_rejected(self):
        payload, calls, _ = call([FakeResponse({})], ss.get_recommendations, ["a"], limit=501)
        self.assertEqual(calls, [])
        self.assertEqual(payload, {"error": "limit must not exceed 500"})


class TransportOwnership(Base):
    def test_api_key_header_is_sent_only_when_configured(self):
        _, calls, _ = call([FakeResponse(PAPER)], ss.get_paper, "abc123")
        self.assertNotIn("x-api-key", calls[0]["headers"])
        with mock.patch.dict("os.environ", {"SEMANTIC_SCHOLAR_API_KEY": "test-s2-key"}):
            _, calls, _ = call([FakeResponse(PAPER)], ss.get_paper, "abc123")
        self.assertEqual(calls[0]["headers"]["x-api-key"], "test-s2-key")

    def test_api_key_never_survives_in_an_error(self):
        with mock.patch.dict("os.environ", {"SEMANTIC_SCHOLAR_API_KEY": "test-s2-key"}):
            raw, _, _ = call([http_error(403, '{"error":"key test-s2-key rejected"}')],
                             ss.get_paper, "abc123")
        self.assertNotIn("test-s2-key", json.dumps(raw))
        self.assertEqual(raw["status"], 403)
        self.assertFalse(raw["retryable"])

    def test_error_envelope_is_the_unified_shape(self):
        payload, calls, _ = call([http_error(404, "not found")], ss.get_paper, "missing")
        self.assertEqual(len(calls), 1)
        self.assertEqual(set(payload), {"error", "status", "url", "retryable"})
        self.assertEqual(payload["status"], 404)
        self.assertEqual(payload["url"], "https://api.semanticscholar.org/graph/v1/paper/missing"
                                        "?fields=paperId%2Ctitle%2Cabstract%2Cyear%2Cauthors"
                                        "%2CcitationCount%2Curl%2CopenAccessPdf%2Cabstract"
                                        "%2Cvenue%2CreferenceCount")

    def test_429_runs_the_six_attempt_ladder(self):
        payload, calls, _ = call([http_error(429, "slow down")], ss.search_papers, "graphene")
        self.assertEqual(len(calls), 6)
        self.assertEqual(payload["status"], 429)
        self.assertTrue(payload["retryable"])

    def test_second_call_to_the_host_is_spaced_by_the_transport_gate(self):
        call([FakeResponse(PAPER)], ss.get_paper, "abc123")
        _, _, slept = call([FakeResponse(PAPER)], ss.get_paper, "abc123")
        waits = [args[0] for args, _ in slept.call_args_list]
        self.assertEqual(len(waits), 1)
        self.assertTrue(0 < waits[0] <= 5.0)


if __name__ == "__main__":
    unittest.main()
