"""Adapter-local contracts: scrubbed envelopes, bounded requests, visible degradation.

Run: python -m unittest tests.test_adapter_contracts -v
"""
import json
import unittest
from unittest import mock

from tests.http_fakes import FakeResponse, stub_urlopen

import academic_http
import arxiv_mcp_server
import crossref_mcp_server
import openalex_mcp_server
import pubmed_mcp_server
import serper_mcp_server


def _send_secret(secret):
    fake, _ = stub_urlopen([FakeResponse(b"{}")])
    with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep"):
        academic_http.fetch_json("https://u.test/x?api_key=" + secret)


class AdapterEnvelopes(unittest.TestCase):
    def test_arxiv_markdown_envelope_is_scrubbed(self):
        secret = "ARXIVSECRET1234567"

        def boom():
            _send_secret(secret)
            raise RuntimeError(f"upstream echoed {secret}")

        payload = arxiv_mcp_server._respond_text(boom)
        self.assertNotIn(secret, payload)
        self.assertIn("<REDACTED>", payload)

    def test_crossref_envelope_is_scrubbed(self):
        secret = "CROSSREFSECRET1234"

        def boom():
            _send_secret(secret)
            raise RuntimeError(f"upstream echoed {secret}")

        payload = crossref_mcp_server._respond(boom)
        self.assertNotIn(secret, payload)
        self.assertIn("<REDACTED>", payload)

    def test_openalex_tool_failure_stays_in_its_own_envelope(self):
        secret = "OPENALEXSECRET1234"

        def boom(path):
            _send_secret(secret)
            raise RuntimeError(f"projection failed on {secret}")

        with mock.patch.object(openalex_mcp_server, "_api", boom):
            payload = openalex_mcp_server.get_work(openalex_id="W1")
        self.assertNotIn(secret, payload)
        self.assertIn("<REDACTED>", payload)
        self.assertIn("openalex", payload)


class OpenAlexRequests(unittest.TestCase):
    def _url(self, tool, **kwargs):
        seen = {}

        def fake_fetch_json(url, **kw):
            seen["url"] = url
            return {"meta": {"count": 1}, "results": []}

        with mock.patch.object(openalex_mcp_server, "fetch_json", fake_fetch_json):
            tool(**kwargs)
        return seen["url"]

    def test_entity_id_cannot_inject_a_query(self):
        url = self._url(openalex_mcp_server.get_work, openalex_id="W1?per_page=100")
        self.assertIn("works/W1%3Fper_page%3D100", url)

    def test_search_never_requests_more_than_it_returns(self):
        url = self._url(openalex_mcp_server.search_works, search="x", per_page=50)
        self.assertIn("per_page=10", url)

    def test_api_key_is_url_encoded(self):
        with mock.patch.object(openalex_mcp_server, "API_KEY", "a&b=c"):
            url = self._url(openalex_mcp_server.get_work, openalex_id="W1")
        self.assertIn("api_key=a%26b%3Dc", url)

    def test_registered_tools_keep_their_parameters(self):
        tools = {tool.name: tool for tool in openalex_mcp_server.mcp._tool_manager.list_tools()}
        self.assertEqual(len(tools), 7)
        self.assertEqual(sorted(tools["search_works"].parameters["properties"]),
                         ["detail", "filter", "page", "per_page", "search", "sort"])


class SerperBounds(unittest.TestCase):
    def _payload(self, **kwargs):
        raw = serper_mcp_server.serper_google_search(q="x", gl="us", hl="en", **kwargs)
        return json.loads(raw)

    def test_num_out_of_range_is_a_structured_error(self):
        self.assertIn("num must be between 1 and 100", self._payload(num=500)["error"])

    def test_page_below_one_is_a_structured_error(self):
        self.assertIn("page must be at least 1", self._payload(page=0)["error"])

    def test_batch_entry_bounds_are_checked_too(self):
        raw = serper_mcp_server.serper_batch_google_search([{"q": "x", "num": 500}])
        self.assertIn("num must be between 1 and 100", json.loads(raw)["error"])


class PubmedQuerySafety(unittest.TestCase):
    def _effective(self, **kwargs):
        def fake_esearch(params):
            return {"count": 0, "idList": [], "queryKey": None, "webEnv": None,
                    "queryTranslation": None}

        with mock.patch.object(pubmed_mcp_server, "_esearch", fake_esearch):
            payload = json.loads(
                pubmed_mcp_server.pubmed_search_articles(query="graphene", **kwargs))
        return payload["effectiveQuery"]

    def test_a_quote_in_a_filter_cannot_close_the_phrase(self):
        self.assertIn('"Nature OR x"[Journal]', self._effective(journal='Nature" OR "x'))

    def test_an_operator_in_an_author_cannot_escape_the_field(self):
        self.assertIn('"Smith] OR cancer[Author]"[Author]',
                      self._effective(author="Smith] OR cancer[Author]"))

    def test_a_delimiter_in_a_citation_field_is_refused(self):
        raw = pubmed_mcp_server.pubmed_lookup_citation(
            [pubmed_mcp_server.Citation(journal="Nature|Science", year="2020")])
        self.assertIn("must not contain", json.loads(raw)["error"])

    def test_an_id_with_a_comma_is_refused(self):
        raw = pubmed_mcp_server.pubmed_convert_ids(["10.1/a,b"], "doi")
        self.assertIn("must not contain a comma", json.loads(raw)["error"])


class PubmedDegradation(unittest.TestCase):
    def test_backfill_reports_an_upstream_failure(self):
        with mock.patch.object(pubmed_mcp_server, "_eutils",
                               side_effect=academic_http.HttpError("boom")):
            self.assertIs(pubmed_mcp_server._backfill_dois([{"pmid": "1"}]), False)

    def test_backfill_reports_success_when_nothing_is_needed(self):
        self.assertIs(pubmed_mcp_server._backfill_dois([{"pmid": "1", "doi": "10.1/x"}]), True)


if __name__ == "__main__":
    unittest.main()
