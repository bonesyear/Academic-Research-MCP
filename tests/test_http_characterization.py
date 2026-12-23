"""Characterization: pin the C3 behaviors that must SURVIVE the transport unification.

Written against the CURRENT code (common._request / OpenAlex._api) and must stay green
after the refactor. Asserts only preserved contracts: URL construction, projection,
validation errors, the three verbatim HTTP message formats, openaire's fallback decision.
Retry counts / envelope keys / OpenAlex UA are intentionally NOT pinned here (they change).
Run: python -m unittest discover -s tests -t . -v   (vendored CPython 3.12)
"""
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
import urllib.parse
from unittest import mock

from tests import http_fakes
from tests.http_fakes import FakeResponse, TEST_EMAIL, call_json, call_tool, http_error, network_error

import core_mcp_server as core
import datacite_mcp_server as datacite
import europepmc_mcp_server as europepmc
import openaire_mcp_server as openaire
import opencitations_mcp_server as opencitations
import unpaywall_mcp_server as unpaywall
import openalex_mcp_server as openalex


def query_of(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


UA = f"AcademicResearchMCP/1.0 (mailto:{TEST_EMAIL})"


class UrlConstruction(unittest.TestCase):
    def test_core_search_url_and_bearer(self):
        _, calls = call_json([FakeResponse({"totalHits": 0, "results": []})],
                             core.core_search, "graphene", 5, 2)
        self.assertEqual(calls[0]["url"],
                         "https://api.core.ac.uk/v3/search/outputs/?q=graphene&limit=5&offset=2")
        self.assertEqual(calls[0]["headers"].get("Authorization"), "Bearer test-core-key")
        self.assertEqual(calls[0]["headers"].get("User-agent"), UA)

    def test_core_get_output_url_quotes_id(self):
        _, calls = call_json([FakeResponse({"id": 9})], core.core_get_output, "a/b")
        self.assertEqual(calls[0]["url"], "https://api.core.ac.uk/v3/outputs/a%2Fb")

    def test_datacite_search_url(self):
        _, calls = call_json([FakeResponse({"meta": {"total": 0}, "data": []})],
                             datacite.datacite_search, "climate", 3)
        self.assertEqual(calls[0]["url"],
                         "https://api.datacite.org/dois?query=climate&page%5Bsize%5D=3")

    def test_datacite_get_doi_quotes_slash(self):
        _, calls = call_json([FakeResponse({"data": {}})], datacite.datacite_get_doi, "10.1234/abc")
        self.assertEqual(calls[0]["url"], "https://api.datacite.org/dois/10.1234%2Fabc")

    def test_europepmc_search_clauses(self):
        _, calls = call_json([FakeResponse({"hitCount": 0, "resultList": {"result": []}})],
                             europepmc.europepmc_search, "cancer", 4, True, True)
        q = query_of(calls[0]["url"])
        self.assertEqual(q["query"], ['(cancer) AND OPEN_ACCESS:Y AND SRC:"PPR"'])
        self.assertEqual(q["format"], ["json"])
        self.assertEqual(q["pageSize"], ["4"])
        self.assertEqual(q["resultType"], ["core"])

    def test_europepmc_fulltext_url_and_accept(self):
        xml = b"<article><body><p>Hello world text</p></body></article>"
        _, calls = call_json([FakeResponse(xml)], europepmc.europepmc_get_fulltext, "PMC7029759")
        self.assertEqual(calls[0]["url"],
                         "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC7029759/fullTextXML")
        self.assertEqual(calls[0]["headers"].get("Accept"), "application/xml")

    def test_opencitations_url_and_token_header(self):
        with mock.patch.object(opencitations, "OPENCITATIONS_TOKEN", "test-oc-token"):
            _, calls = call_json([FakeResponse([])], opencitations.opencitations_citations, "10.1/xyz")
        self.assertEqual(calls[0]["url"],
                         "https://api.opencitations.net/index/v2/citations/doi:10.1%2Fxyz")
        self.assertEqual(calls[0]["headers"].get("Authorization"), "test-oc-token")

    def test_unpaywall_url_carries_email(self):
        _, calls = call_json([FakeResponse({"doi": "10.1/abc", "is_oa": False})],
                             unpaywall.unpaywall_lookup, "10.1/abc")
        self.assertEqual(calls[0]["url"],
                         f"https://api.unpaywall.org/v2/10.1%2Fabc?email={urllib.parse.quote(TEST_EMAIL)}")

    def test_openalex_search_works_url(self):
        _, calls = call_json([FakeResponse({"meta": {"count": 0}, "results": []})],
                             openalex.search_works, "graphene", 5)
        self.assertEqual(calls[0]["url"],
                         "https://api.openalex.org/works?search=graphene&per_page=5&page=1&sort=cited_by_count%3Adesc")

    def test_openalex_get_work_url(self):
        _, calls = call_json([FakeResponse({"id": "W123"})], openalex.get_work, "W123")
        self.assertEqual(calls[0]["url"], "https://api.openalex.org/works/W123")


class Projection(unittest.TestCase):
    def test_core_item_projection(self):
        item = {"id": 1, "doi": "10.1/x", "title": "T", "authors": ["A"], "yearPublished": 2020,
                "documentType": "article", "abstract": "<p>hello</p>", "downloadUrl": "https://d",
                "sourceFulltextUrls": ["https://s"], "fullText": "body"}
        payload, _ = call_json([FakeResponse({"totalHits": 7, "limit": 10, "offset": 0, "results": [item]})],
                               core.core_search, "q")
        self.assertEqual(payload["total_hits"], 7)
        row = payload["results"][0]
        self.assertEqual(row["doi"], "10.1/x")
        self.assertEqual(row["year"], 2020)
        self.assertEqual(row["abstract"], "hello")
        self.assertTrue(row["full_text_available"])

    def test_core_full_text_truncation_flag(self):
        item = {"id": 1, "fullText": "abcdefghij"}
        payload, _ = call_json([FakeResponse(item)], core.core_get_output, "1", True, 4)
        self.assertEqual(payload["full_text"], "abcd")
        self.assertTrue(payload["full_text_truncated"])

    def test_datacite_item_projection(self):
        item = {"attributes": {"doi": "10.1/d", "titles": [{"title": "T"}],
                               "creators": [{"name": "C"}], "publisher": "P", "publicationYear": 2021,
                               "descriptions": [{"description": "<b>desc</b>"}], "citationCount": 3}}
        payload, _ = call_json([FakeResponse({"meta": {"total": 1}, "data": [item]})],
                               datacite.datacite_search, "q")
        self.assertEqual(payload["total"], 1)
        row = payload["results"][0]
        self.assertEqual(row["doi"], "10.1/d")
        self.assertEqual(row["creators"], ["C"])
        self.assertEqual(row["description"], "desc")
        self.assertEqual(row["citation_count"], 3)

    def test_europepmc_item_projection(self):
        item = {"id": "1", "source": "MED", "pmid": "123", "pmcid": "PMC1", "doi": "10.1/e",
                "title": "T", "authorString": "A B", "pubYear": "2019", "abstractText": "abs",
                "citedByCount": 2, "isOpenAccess": "Y",
                "pubTypeList": {"pubType": ["journal"]},
                "fullTextUrlList": {"fullTextUrl": [{"url": "https://f"}]}}
        payload, _ = call_json([FakeResponse({"hitCount": 1, "resultList": {"result": [item]}})],
                               europepmc.europepmc_search, "q")
        row = payload["results"][0]
        self.assertEqual(row["pmcid"], "PMC1")
        self.assertEqual(row["year"], "2019")
        self.assertEqual(row["publication_types"], ["journal"])
        self.assertEqual(row["full_text_links"], [{"url": "https://f"}])

    def test_europepmc_fulltext_text_and_truncation(self):
        xml = b"<article><body><p>Hello world text</p></body></article>"
        payload, _ = call_json([FakeResponse(xml)], europepmc.europepmc_get_fulltext, "pmc7029759", 5)
        self.assertEqual(payload["pmcid"], "PMC7029759")
        self.assertEqual(payload["full_text"], "Hello")
        self.assertEqual(payload["characters"], len("Hello world text"))
        self.assertTrue(payload["truncated"])

    def test_opencitations_list_slicing(self):
        rows = [{"citing": f"c{i}"} for i in range(5)]
        payload, _ = call_json([FakeResponse(rows)], opencitations.opencitations_citations, "10.1/x", 2)
        self.assertEqual(payload["total_available"], 5)
        self.assertEqual(payload["returned"], 2)
        self.assertEqual(len(payload["results"]), 2)
        self.assertEqual(payload["kind"], "citations")

    def test_unpaywall_projection(self):
        loc = {"host_type": "publisher", "license": "cc-by", "version": "publishedVersion",
               "url": "https://u", "url_for_pdf": "https://p"}
        payload, _ = call_json([FakeResponse({"doi": "10.1/u", "title": "T", "year": 2022,
                                             "is_oa": True, "oa_status": "gold",
                                             "best_oa_location": loc, "oa_locations": [loc]})],
                               unpaywall.unpaywall_lookup, "10.1/u")
        self.assertTrue(payload["is_open_access"])
        self.assertEqual(payload["oa_status"], "gold")
        self.assertEqual(payload["best_oa_location"]["url_for_pdf"], "https://p")
        self.assertEqual(len(payload["oa_locations"]), 1)

    def test_openalex_summary_projection(self):
        work = {"id": "W1", "doi": "https://doi.org/10.1/w", "display_name": "Title",
                "publication_year": 2020, "type": "article", "cited_by_count": 9,
                "primary_location": {"source": {"display_name": "Src"}, "pdf_url": "https://pdf"},
                "authorships": [{"author": {"id": "A1", "display_name": "Auth"}}],
                "abstract_inverted_index": {"hello": [0]}}
        payload, _ = call_json([FakeResponse({"meta": {"count": 42}, "results": [work]})],
                               openalex.search_works, "q", 5)
        self.assertEqual(payload["total"], 42)
        self.assertEqual(payload["detail"], "summary")
        row = payload["results"][0]
        self.assertEqual(row["title"], "Title")
        self.assertEqual(row["source"], "Src")
        self.assertEqual(row["authors"], [{"id": "A1", "display_name": "Auth"}])
        self.assertTrue(row["has_abstract"])

    def test_openalex_full_detail_keeps_raw_record(self):
        work = {"id": "W1", "display_name": "Title", "extra_field": "keep"}
        payload, _ = call_json([FakeResponse({"meta": {"count": 1}, "results": [work]})],
                               openalex.search_works, "q", 5, 1, "cited_by_count:desc", "", "full")
        self.assertEqual(payload["detail"], "full")
        self.assertEqual(payload["results"][0]["extra_field"], "keep")

    def test_openalex_get_work_returns_raw(self):
        work = {"id": "W1", "display_name": "T"}
        payload, _ = call_json([FakeResponse(work)], openalex.get_work, "W1")
        self.assertEqual(payload, work)


class PreservedValidationErrors(unittest.TestCase):
    def test_core_missing_key_shape_is_exact(self):
        with mock.patch.object(core, "CORE_KEY", ""):
            payload, calls = call_json([FakeResponse({})], core.core_search, "q")
        self.assertEqual(payload, {"error": "CORE_API_KEY is not configured"})
        self.assertEqual(calls, [])

    def test_europepmc_bad_pmcid_shape_is_exact(self):
        payload, calls = call_json([FakeResponse(b"")], europepmc.europepmc_get_fulltext, "123")
        self.assertEqual(payload, {"error": "pmcid must look like PMC7029759"})
        self.assertEqual(calls, [])

    def test_openalex_bad_detail(self):
        payload, calls = call_json([FakeResponse({})], openalex.search_works, "q", 10, 1,
                                   "cited_by_count:desc", "", "bogus")
        self.assertEqual(payload["source"], "openalex")
        self.assertIn("Invalid detail value", payload["error"])
        self.assertEqual(calls, [])

    def test_openalex_bad_entity_type_is_plain_string(self):
        raw, calls = call_tool([FakeResponse({})], openalex.get_entity, "bogus", "X1")
        self.assertTrue(raw.startswith("Invalid entity_type."))
        self.assertEqual(calls, [])


class VerbatimHttpMessages(unittest.TestCase):
    """The three message formats must survive byte-for-byte (envelope keys may grow)."""

    def test_http_error_message_format(self):
        payload, _ = call_json([http_error(404, "not found detail")], datacite.datacite_search, "q")
        self.assertEqual(payload["error"], "HTTP 404: not found detail")

    def test_network_error_message_format(self):
        payload, _ = call_json([network_error("timed out")], datacite.datacite_search, "q")
        self.assertEqual(payload["error"], "Network error: timed out")

    def test_non_json_message_format(self):
        payload, _ = call_json([FakeResponse(b"<html>oops</html>")], datacite.datacite_search, "q")
        self.assertEqual(payload["error"], "Upstream returned a non-JSON response")

    def test_http_detail_is_bounded_to_400_chars(self):
        payload, _ = call_json([http_error(500, "x" * 900)], datacite.datacite_search, "q")
        self.assertEqual(payload["error"], "HTTP 500: " + "x" * 400)


class OpenaireFallbackDecision(unittest.TestCase):
    def setUp(self):
        self.ok = FakeResponse({"header": {"total": 0}, "results": []})

    def test_401_falls_back_to_anonymous(self):
        with mock.patch.object(openaire, "_openaire_token", return_value="test-token"):
            payload, calls = call_json([http_error(401, "Token expired"), self.ok],
                                       openaire.openaire_search, "q")
        self.assertEqual(payload["authentication"], "anonymous (expired token ignored)")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["headers"].get("Authorization"), "Bearer test-token")
        self.assertNotIn("Authorization", calls[1]["headers"])

    def test_403_falls_back_to_anonymous(self):
        with mock.patch.object(openaire, "_openaire_token", return_value="test-token"):
            payload, calls = call_json([http_error(403, "forbidden"), self.ok],
                                       openaire.openaire_search, "q")
        self.assertEqual(payload["authentication"], "anonymous (expired token ignored)")
        self.assertEqual(len(calls), 2)

    def test_token_expired_body_falls_back(self):
        with mock.patch.object(openaire, "_openaire_token", return_value="test-token"):
            payload, calls = call_json([http_error(400, "Token expired"), self.ok],
                                       openaire.openaire_search, "q")
        self.assertEqual(payload["authentication"], "anonymous (expired token ignored)")
        self.assertEqual(len(calls), 2)

    def test_other_failure_does_not_fall_back(self):
        with mock.patch.object(openaire, "_openaire_token", return_value="test-token"):
            payload, calls = call_json([http_error(500, "boom")], openaire.openaire_search, "q")
        self.assertIn("error", payload)
        self.assertTrue(payload["error"].startswith("HTTP 500"))
        self.assertTrue(all(c["headers"].get("Authorization") == "Bearer test-token" for c in calls))

    def test_no_token_is_anonymous_single_call(self):
        with mock.patch.object(openaire, "_openaire_token", return_value=""):
            payload, calls = call_json([self.ok], openaire.openaire_search, "q")
        self.assertEqual(payload["authentication"], "anonymous")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("Authorization", calls[0]["headers"])


class OpenAIRETokenCache(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cache = Path(self._tmp.name) / "tokens" / "openaire.json"
        for name, value in (("OPENAIRE_TOKEN_CACHE", str(self.cache)),
                            ("OPENAIRE_REFRESH_TOKEN", "seed-refresh"),
                            ("_OPENAIRE_ACCESS", {"token": "", "expires_at": 0})):
            patcher = mock.patch.object(openaire, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.token_ok = FakeResponse({"access_token": "acc-1", "refresh_token": "rotated-1",
                                      "expires_in": 600})
        self.search_ok = FakeResponse({"header": {"total": 0}, "results": []})

    def test_rotated_token_saved_atomically_with_private_mode_and_no_tmp_leftovers(self):
        payload, calls = call_json([self.token_ok, self.search_ok], openaire.openaire_search, "q")
        self.assertEqual(payload["authentication"], "token")
        self.assertEqual(len(calls), 2)
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")),
                         {"refresh_token": "rotated-1"})
        self.assertEqual(list(self.cache.parent.iterdir()), [self.cache])
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.cache.stat().st_mode), 0o600)

    def test_unwritable_cache_never_fails_the_token_or_search_and_leaves_no_tmp(self):
        with mock.patch.object(openaire.os, "replace",
                               side_effect=PermissionError("read-only cache dir")):
            payload, calls = call_json([self.token_ok, self.search_ok],
                                       openaire.openaire_search, "q")
        self.assertEqual(payload["authentication"], "token")
        self.assertEqual(len(calls), 2)
        self.assertFalse(self.cache.exists())
        self.assertEqual(list(self.cache.parent.iterdir()), [])

    def test_failed_replace_preserves_an_existing_cache_file(self):
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text(json.dumps({"refresh_token": "previous-refresh"}), encoding="utf-8")
        with mock.patch.object(openaire.os, "replace",
                               side_effect=PermissionError("locked file")):
            payload, _ = call_json([self.token_ok, self.search_ok], openaire.openaire_search, "q")
        self.assertEqual(payload["authentication"], "token")
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")),
                         {"refresh_token": "previous-refresh"})
        self.assertEqual(list(self.cache.parent.iterdir()), [self.cache])


class OpenAIRETokenFallback(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cache = Path(self._tmp.name) / "openaire_token_cache.json"
        for name, value in (("OPENAIRE_TOKEN_CACHE", str(self.cache)),
                            ("OPENAIRE_REFRESH_TOKEN", "store-rt"),
                            ("_OPENAIRE_ACCESS", {"token": "", "expires_at": 0})):
            patcher = mock.patch.object(openaire, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.search_ok = FakeResponse({"header": {"total": 0}, "results": []})

    def _write_cache(self, token):
        self.cache.write_text(json.dumps({"refresh_token": token}), encoding="utf-8")

    @staticmethod
    def _rt(call):
        return query_of(call["url"]).get("refreshToken", [""])[0]

    def test_rejected_cache_token_falls_back_to_store_and_self_heals_cache(self):
        self._write_cache("stale-cache-rt")
        token_store_ok = FakeResponse({
            "access_token": "acc-store", "refresh_token": "rotated-store-rt", "expires_in": 600})
        payload, calls = call_json(
            [http_error(400, '{"error":"invalid_grant"}'), token_store_ok, self.search_ok],
            openaire.openaire_search, "q")
        self.assertEqual(set(payload), {"header", "authentication", "results"})
        self.assertEqual(payload["authentication"], "token")
        self.assertEqual(len(calls), 3)
        self.assertEqual(self._rt(calls[0]), "stale-cache-rt")
        self.assertEqual(self._rt(calls[1]), "store-rt")
        self.assertEqual(calls[2]["headers"].get("Authorization"), "Bearer acc-store")
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")),
                         {"refresh_token": "rotated-store-rt"})
        raw = json.dumps(payload)
        for secret in ("stale-cache-rt", "store-rt", "rotated-store-rt", "acc-store"):
            self.assertNotIn(secret, raw)

    def test_missing_cache_uses_store_token(self):
        token_ok = FakeResponse({"access_token": "acc-1", "refresh_token": "rot-1"})
        payload, calls = call_json([token_ok, self.search_ok], openaire.openaire_search, "q")
        self.assertEqual(payload["authentication"], "token")
        self.assertEqual(len(calls), 2)
        self.assertEqual(self._rt(calls[0]), "store-rt")
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")),
                         {"refresh_token": "rot-1"})

    def test_transient_exchange_failures_never_replay_store_candidate(self):
        cases = (
            ("network", network_error("timed out")),
            ("429", http_error(429, "rate limit")),
            ("503", http_error(503, "upstream down")),
        )
        for label, error in cases:
            with self.subTest(case=label):
                self._write_cache("cache-rt")
                payload, calls = call_json(
                    [error, error, error, self.search_ok], openaire.openaire_search, "q")
                self.assertEqual(payload["authentication"],
                                 "anonymous (token exchange unavailable)")
                self.assertEqual(len(calls), 4)
                exchange_rts = [self._rt(c) for c in calls[:-1]]
                self.assertTrue(exchange_rts)
                self.assertEqual(set(exchange_rts), {"cache-rt"})
                self.assertEqual(self._rt(calls[-1]), "")
                self.assertNotIn("Authorization", calls[-1]["headers"])
                self.assertNotIn("cache-rt", json.dumps(payload))
                self.assertNotIn("store-rt", json.dumps(payload))

    def test_all_candidates_rejected_searches_anonymously_and_labels_reason(self):
        self._write_cache("bad-cache-rt")
        with mock.patch.object(openaire, "OPENAIRE_REFRESH_TOKEN", "bad-store-rt"):
            payload, calls = call_json(
                [http_error(400, "invalid_grant"), http_error(401, "invalid_grant"), self.search_ok],
                openaire.openaire_search, "q")
        self.assertEqual(payload["authentication"], "anonymous (refresh token rejected)")
        self.assertIn("results", payload)
        self.assertNotIn("error", payload)
        self.assertEqual(len(calls), 3)
        self.assertEqual([self._rt(c) for c in calls],
                         ["bad-cache-rt", "bad-store-rt", ""])
        self.assertNotIn("Authorization", calls[-1]["headers"])
        self.assertNotIn("bad-cache-rt", json.dumps(payload))
        self.assertNotIn("bad-store-rt", json.dumps(payload))

        with mock.patch.object(openaire, "OPENAIRE_REFRESH_TOKEN", ""):
            self.cache.unlink()
            later, _ = call_json([self.search_ok], openaire.openaire_search, "q")
        self.assertEqual(later["authentication"], "anonymous")

    def test_identical_cache_and_store_tokens_are_exchanged_once(self):
        self._write_cache("same-rt")
        with mock.patch.object(openaire, "OPENAIRE_REFRESH_TOKEN", "same-rt"):
            payload, calls = call_json([http_error(400, "invalid_grant"), self.search_ok],
                                       openaire.openaire_search, "q")
        self.assertEqual(payload["authentication"], "anonymous (refresh token rejected)")
        self.assertEqual(len(calls), 2)
        self.assertEqual(self._rt(calls[0]), "same-rt")

    def test_no_candidates_sends_no_exchange_request(self):
        with mock.patch.object(openaire, "OPENAIRE_REFRESH_TOKEN", ""):
            payload, calls = call_json([self.search_ok], openaire.openaire_search, "q")
        self.assertEqual(payload["authentication"], "anonymous")
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()