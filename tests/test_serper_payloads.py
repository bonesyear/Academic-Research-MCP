"""Payload and fidelity contract for the 3 Serper tools.

Covers the X-API-KEY auth, the body that omits the fields Node left undefined, and the hidden batch
handler ADR-0023 made public: a bare JSON array to the same /search endpoint, capped at 10 queries.
Run: python -m unittest tests.test_serper_payloads -v   (vendored CPython 3.12)
"""
import json
import os
import unittest
from unittest import mock

from tests import http_fakes
from tests.http_fakes import FakeResponse, http_error

import academic_http
import serper_mcp_server as serper


RESULT = {"searchParameters": {"q": "graphene", "gl": "us"}, "organic": [{"title": "T"}]}


def call(script, fn, *args, **kwargs):
    """Like http_fakes.call_json, but keeps the Request so method, body and headers stay observable."""
    calls = []

    def fake(req, timeout=None):
        calls.append({"url": req.full_url, "method": req.get_method(), "data": req.data,
                      "headers": {k.lower(): v for k, v in req.headers.items()}})
        item = script[min(len(calls) - 1, len(script) - 1)]
        if isinstance(item, Exception):
            http_fakes.raise_outcome(item)
        return item

    with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep"):
        raw = fn(*args, **kwargs)
    return json.loads(raw), calls


def body_of(calls, index=0):
    return json.loads(calls[index]["data"])


class Base(unittest.TestCase):
    def setUp(self):
        # The per-host gate is process state; without this a later test inherits an earlier wait.
        academic_http._NEXT_ALLOWED.clear()
        env = mock.patch.dict(os.environ, {"SERPER_API_KEY": "test-serper-key"})
        env.start()
        self.addCleanup(env.stop)


class Search(Base):
    def test_search_posts_only_the_given_fields_with_the_key_header(self):
        payload, calls = call([FakeResponse(RESULT)], serper.serper_google_search,
                              "graphene", "us", "en")
        self.assertEqual(payload, RESULT)
        self.assertEqual(calls[0]["method"], "POST")
        self.assertEqual(calls[0]["url"], serper.SEARCH_URL)
        self.assertEqual(calls[0]["headers"]["x-api-key"], "test-serper-key")
        self.assertEqual(body_of(calls), {"q": "graphene", "gl": "us", "hl": "en"})

    def test_optional_fields_reach_the_body_when_given(self):
        _, calls = call([FakeResponse(RESULT)], serper.serper_google_search, "q", "us", "en",
                        location="Seattle", num=20, tbs="qdr:d", page=2, autocorrect=False)
        self.assertEqual(body_of(calls), {"q": "q", "gl": "us", "hl": "en", "location": "Seattle",
                                          "num": 20, "tbs": "qdr:d", "page": 2,
                                          "autocorrect": False})

    def test_a_missing_query_region_or_language_fails_before_any_request(self):
        for args in (("", "us", "en"), ("q", "", "en"), ("q", "us", "")):
            with self.subTest(args=args):
                payload, calls = call([FakeResponse(RESULT)], serper.serper_google_search, *args)
                self.assertEqual(
                    payload,
                    {"error": "Search query and region code and language are required"})
                self.assertEqual(calls, [])


class Batch(Base):
    def test_batch_posts_a_bare_array_to_the_search_endpoint(self):
        queries = [{"q": "a", "gl": "us", "hl": "en"}, {"q": "b", "gl": "us", "hl": "en"}]
        results = [{"organic": []}, {"organic": []}]
        payload, calls = call([FakeResponse(results)], serper.serper_batch_google_search, queries)
        self.assertEqual(calls[0]["url"], serper.SEARCH_URL)
        self.assertEqual(calls[0]["method"], "POST")
        self.assertIsInstance(json.loads(calls[0]["data"]), list)
        self.assertEqual(json.loads(calls[0]["data"]), queries)
        self.assertEqual(payload, results)

    def test_batch_accepts_exactly_ten_queries(self):
        queries = [{"q": f"q{i}"} for i in range(10)]
        _, calls = call([FakeResponse([{}] * 10)], serper.serper_batch_google_search, queries)
        self.assertEqual(len(calls), 1)

    def test_batch_refuses_more_than_ten_queries(self):
        queries = [{"q": f"q{i}"} for i in range(11)]
        payload, calls = call([FakeResponse([{}] * 11)], serper.serper_batch_google_search, queries)
        self.assertEqual(payload, {"error": "Batch search accepts at most 10 queries"})
        self.assertEqual(calls, [])

    def test_batch_refuses_an_empty_array(self):
        payload, calls = call([FakeResponse([])], serper.serper_batch_google_search, [])
        self.assertEqual(payload, {"error": "Batch search requires at least one query"})
        self.assertEqual(calls, [])

    def test_batch_refuses_an_entry_without_a_query(self):
        for queries in ([{"gl": "us"}], ["graphene"], [None]):
            with self.subTest(queries=queries):
                payload, calls = call([FakeResponse([])], serper.serper_batch_google_search,
                                      queries)
                self.assertEqual(
                    payload, {"error": "Every batch query must be an object with a non-empty q"})
                self.assertEqual(calls, [])

    def test_batch_rejects_non_integer_and_bool_num_and_page_before_request(self):
        bad_entries = (
            ({"num": "20"}, "num must be between 1 and 100"),
            ({"num": True}, "num must be between 1 and 100"),
            ({"num": 20.0}, "num must be between 1 and 100"),
            ({"num": 101}, "num must be between 1 and 100"),
            ({"page": "1"}, "page must be at least 1"),
            ({"page": True}, "page must be at least 1"),
            ({"page": 1.5}, "page must be at least 1"),
            ({"page": 0}, "page must be at least 1"),
        )
        for extra, error in bad_entries:
            with self.subTest(extra=extra):
                payload, calls = call([FakeResponse([{}])], serper.serper_batch_google_search,
                                      [{"q": "graphene", **extra}])
                self.assertEqual(payload, {"error": error})
                self.assertEqual(calls, [])

    def test_batch_accepts_integer_num_and_page(self):
        payload, calls = call([FakeResponse([RESULT])], serper.serper_batch_google_search,
                              [{"q": "graphene", "num": 20, "page": 2}])
        self.assertEqual(payload, [RESULT])
        self.assertEqual(body_of(calls), [{"q": "graphene", "num": 20, "page": 2}])


class Scrape(Base):
    def test_scrape_posts_the_camel_case_flag(self):
        payload, calls = call([FakeResponse({"text": "hello"})], serper.serper_scrape, "https://x")
        self.assertEqual(calls[0]["url"], serper.SCRAPE_URL)
        self.assertEqual(body_of(calls), {"url": "https://x", "includeMarkdown": False})
        self.assertEqual(payload, {"text": "hello"})

    def test_scrape_requires_a_url(self):
        payload, calls = call([FakeResponse({})], serper.serper_scrape, "")
        self.assertEqual(payload, {"error": "URL is required for scraping"})
        self.assertEqual(calls, [])


class Credentials(Base):
    def test_a_missing_key_is_a_plain_error_with_no_request(self):
        with mock.patch.dict(os.environ, {"SERPER_API_KEY": ""}):
            payload, calls = call([FakeResponse(RESULT)], serper.serper_google_search,
                                  "q", "us", "en")
        self.assertEqual(payload, {"error": "SERPER_API_KEY is not configured"})
        self.assertEqual(calls, [])


class FailureEnvelopes(Base):
    def test_a_5xx_is_retried_and_the_key_never_survives(self):
        payload, calls = call([http_error(500, '{"message":"test-serper-key"}')],
                              serper.serper_google_search, "q", "us", "en")
        self.assertEqual(len(calls), 3)
        self.assertEqual(payload["status"], 500)
        self.assertIs(payload["retryable"], True)
        self.assertNotIn("test-serper-key", json.dumps(payload))

    def test_a_403_is_not_retried(self):
        payload, calls = call([http_error(403, "forbidden")], serper.serper_google_search,
                              "q", "us", "en")
        self.assertEqual(len(calls), 1)
        self.assertEqual(payload["status"], 403)
        self.assertIs(payload["retryable"], False)

    def test_a_network_failure_has_no_status(self):
        payload, _ = call([http_fakes.network_error("timed out")], serper.serper_scrape, "https://x")
        self.assertIsNone(payload["status"])
        self.assertIs(payload["retryable"], True)
        self.assertIn("Network error", payload["error"])


if __name__ == "__main__":
    unittest.main()
