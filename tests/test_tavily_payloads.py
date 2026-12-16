"""Payload and fidelity contract for the 6 Tavily tools.

Lands spec quirks 8 and 9: keyless mode, the DEFAULT_PARAMETERS override, the country/time_range
interaction and empty-value stripping (8); the submit+poll research split, the process-level
X-Session-Id and the refusal to fall back to SSE on 400 research_stream_required (9).
Run: python -m unittest tests.test_tavily_payloads -v   (vendored CPython 3.12)
"""
import json
import os
import unittest
from unittest import mock

from tests import http_fakes
from tests.http_fakes import FakeResponse, http_error

import academic_http
import tavily_mcp_server as tavily


SEARCH_BODY = {"query": "graphene", "results": [{"title": "T", "url": "https://u", "content": "c"}]}


class _Clock:
    """A monotonic clock that advances by a fixed step per read, so a poll loop terminates."""

    def __init__(self, step):
        self.now = 1000.0
        self.step = step

    def __call__(self):
        value = self.now
        self.now += self.step
        return value


def call(script, fn, *args, clock_step=0.0, **kwargs):
    """Like http_fakes.call_json, but keeps the Request so method, body and headers stay observable."""
    calls = []

    def fake(req, timeout=None):
        calls.append({"url": req.full_url, "method": req.get_method(), "data": req.data,
                      "headers": {k.lower(): v for k, v in req.headers.items()}})
        item = script[min(len(calls) - 1, len(script) - 1)]
        if isinstance(item, Exception):
            http_fakes.raise_outcome(item)
        return item

    with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep"), \
            mock.patch("time.monotonic", _Clock(clock_step)):
        raw = fn(*args, **kwargs)
    return json.loads(raw), calls


def body_of(calls, index=0):
    return json.loads(calls[index]["data"])


class Base(unittest.TestCase):
    def setUp(self):
        # The per-host gate is process state; without this a later test inherits an earlier wait.
        academic_http._NEXT_ALLOWED.clear()
        # Keyless is the default under test; the ambient environment may carry a real key.
        env = mock.patch.dict(os.environ, {"TAVILY_API_KEY": "", "TAVILY_HUMAN_ID": "",
                                           "DEFAULT_PARAMETERS": ""})
        env.start()
        self.addCleanup(env.stop)


class Mode(Base):
    def test_keyless_sends_the_keyless_headers_and_no_credential(self):
        payload, calls = call([FakeResponse(SEARCH_BODY)], tavily.tavily_search, "graphene")
        headers = calls[0]["headers"]
        self.assertNotIn("authorization", headers)
        self.assertEqual(headers["x-tavily-access-mode"], "keyless")
        self.assertEqual(headers["x-client-source"], "tavily-mcp-keyless")
        self.assertEqual(headers["x-session-id"], tavily.SESSION_ID)
        self.assertNotIn("api_key", body_of(calls))
        self.assertEqual(payload, SEARCH_BODY)

    def test_a_key_switches_to_bearer_auth_and_a_body_credential(self):
        with mock.patch.dict(os.environ, {"TAVILY_API_KEY": "test-tavily-key"}):
            _, calls = call([FakeResponse(SEARCH_BODY)], tavily.tavily_search, "graphene")
        headers = calls[0]["headers"]
        self.assertEqual(headers["authorization"], "Bearer test-tavily-key")
        self.assertEqual(headers["x-client-source"], "MCP")
        self.assertNotIn("x-tavily-access-mode", headers)
        self.assertEqual(body_of(calls)["api_key"], "test-tavily-key")

    def test_the_session_id_is_process_level_and_shared_by_every_tool(self):
        _, search = call([FakeResponse(SEARCH_BODY)], tavily.tavily_search, "x")
        _, extract = call([FakeResponse({"results": []})], tavily.tavily_extract, ["https://u"])
        self.assertEqual(search[0]["headers"]["x-session-id"], tavily.SESSION_ID)
        self.assertEqual(extract[0]["headers"]["x-session-id"], tavily.SESSION_ID)

    def test_a_human_id_is_forwarded_when_configured(self):
        with mock.patch.dict(os.environ, {"TAVILY_HUMAN_ID": "tester"}):
            _, calls = call([FakeResponse(SEARCH_BODY)], tavily.tavily_search, "x")
        self.assertEqual(calls[0]["headers"]["x-human-id"], "tester")


class SearchParameters(Base):
    def test_country_forces_the_general_topic(self):
        _, calls = call([FakeResponse(SEARCH_BODY)], tavily.tavily_search, "x", country="us")
        self.assertEqual(body_of(calls)["topic"], "general")

    def test_no_country_sends_no_topic(self):
        _, calls = call([FakeResponse(SEARCH_BODY)], tavily.tavily_search, "x")
        self.assertNotIn("topic", body_of(calls))

    def test_dates_drop_the_time_range(self):
        _, calls = call([FakeResponse(SEARCH_BODY)], tavily.tavily_search, "x",
                        time_range="week", start_date="2026-01-01")
        body = body_of(calls)
        self.assertEqual(body["start_date"], "2026-01-01")
        self.assertNotIn("time_range", body)

    def test_a_time_range_survives_without_dates(self):
        _, calls = call([FakeResponse(SEARCH_BODY)], tavily.tavily_search, "x", time_range="week")
        self.assertEqual(body_of(calls)["time_range"], "week")

    def test_empty_values_are_stripped_but_false_survives(self):
        _, calls = call([FakeResponse(SEARCH_BODY)], tavily.tavily_search, "x",
                        include_raw_content=False, include_domains=[], exclude_domains=[])
        self.assertEqual(body_of(calls),
                         {"query": "x", "max_results": 5, "include_raw_content": False})

    def test_default_parameters_override_only_declared_keys(self):
        raw = '{"max_results": 20, "search_depth": "advanced", "nope": 1}'
        with mock.patch.dict(os.environ, {"DEFAULT_PARAMETERS": raw}):
            _, calls = call([FakeResponse(SEARCH_BODY)], tavily.tavily_search, "x")
        body = body_of(calls)
        self.assertEqual(body["max_results"], 20)
        self.assertEqual(body["search_depth"], "advanced")
        self.assertNotIn("nope", body)

    def test_default_parameters_must_be_a_json_object(self):
        for raw in ("[1,2]", "not json", '"text"'):
            with self.subTest(raw=raw):
                with mock.patch.dict(os.environ, {"DEFAULT_PARAMETERS": raw}):
                    _, calls = call([FakeResponse(SEARCH_BODY)], tavily.tavily_search, "x")
                self.assertEqual(body_of(calls), {"query": "x", "max_results": 5})


class ResearchSplit(Base):
    def test_submit_returns_the_request_id_and_is_never_replayed(self):
        payload, calls = call([http_error(500, "boom"), FakeResponse({"request_id": "r1"})],
                              tavily.tavily_research_submit, "what is graphene")
        self.assertEqual(len(calls), 1)
        self.assertEqual(payload["status"], 500)

    def test_submit_body_carries_the_model_default(self):
        _, calls = call([FakeResponse({"request_id": "r1"})], tavily.tavily_research_submit, "q")
        self.assertEqual(body_of(calls), {"input": "q", "model": "auto"})

    def test_submit_refuses_the_streaming_tier_instead_of_falling_back(self):
        body = json.dumps({"detail": {"error_code": "research_stream_required"}})
        payload, calls = call([http_error(400, body)], tavily.tavily_research_submit, "q",
                              model="pro")
        self.assertEqual(len(calls), 1)
        self.assertEqual(set(payload), {"error"})
        self.assertIn("research_stream_required", payload["error"])

    def test_submit_without_a_request_id_is_an_error(self):
        payload, _ = call([FakeResponse({"status": "queued"})], tavily.tavily_research_submit, "q")
        self.assertEqual(payload, {"error": "No request_id returned from research endpoint"})

    def test_poll_reads_the_task_once_when_it_is_complete(self):
        payload, calls = call([FakeResponse({"request_id": "r1", "status": "completed",
                                             "content": "report"})],
                              tavily.tavily_research_poll, "r1")
        self.assertEqual(payload["content"], "report")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["method"], "GET")
        self.assertTrue(calls[0]["url"].endswith("/research/r1"))
        self.assertIsNone(calls[0]["data"])

    def test_poll_returns_a_non_terminal_status_after_its_wait(self):
        payload, calls = call([FakeResponse({"request_id": "r1", "status": "in_progress"})],
                              tavily.tavily_research_poll, "r1", max_wait_seconds=1,
                              clock_step=1.0)
        self.assertEqual(payload["status"], "in_progress")
        self.assertGreaterEqual(len(calls), 1)

    def test_poll_reports_a_failed_task_as_an_error(self):
        payload, _ = call([FakeResponse({"status": "failed"})], tavily.tavily_research_poll, "r1")
        self.assertEqual(payload, {"error": "Research task failed"})


class PayloadShapes(Base):
    def test_crawl_previews_each_page_at_200_characters(self):
        body = {"base_url": "https://x", "results": [
            {"url": "https://x/a", "raw_content": "a" * 250},
            {"url": "https://x/b", "raw_content": "short"}]}
        payload, calls = call([FakeResponse(body)], tavily.tavily_crawl, "https://x")
        self.assertEqual(payload["base_url"], "https://x")
        self.assertEqual(payload["results"][0], {"url": "https://x/a", "raw_content": "a" * 200,
                                                 "raw_content_truncated": True})
        self.assertEqual(payload["results"][1], {"url": "https://x/b", "raw_content": "short",
                                                 "raw_content_truncated": False})
        self.assertEqual(body_of(calls)["chunks_per_source"], 3)

    def test_extract_sends_only_the_given_fields(self):
        _, calls = call([FakeResponse({"results": []})], tavily.tavily_extract, ["https://u"],
                        extract_depth="advanced")
        self.assertEqual(body_of(calls), {"urls": ["https://u"], "extract_depth": "advanced"})

    def test_map_returns_the_raw_payload(self):
        body = {"base_url": "https://x", "results": ["https://x/a", "https://x/b"]}
        payload, calls = call([FakeResponse(body)], tavily.tavily_map, "https://x")
        self.assertEqual(payload, body)
        self.assertEqual(calls[0]["method"], "POST")


class FailureEnvelopes(Base):
    def test_a_keyed_429_is_retried_and_never_leaks_the_key(self):
        with mock.patch.dict(os.environ, {"TAVILY_API_KEY": "test-tavily-key"}):
            payload, calls = call([http_error(429, '{"detail":"test-tavily-key"}')],
                                  tavily.tavily_search, "x")
        self.assertEqual(len(calls), 3)
        self.assertEqual(payload["status"], 429)
        self.assertIs(payload["retryable"], True)
        self.assertNotIn("test-tavily-key", json.dumps(payload))

    def test_a_keyless_cap_is_reported_once_as_a_recoverable_envelope(self):
        envelope = {"error": {"code": "keyless_rate_limit", "message": "cap reached",
                              "retry_after_seconds": 60,
                              "next_actions": [{"type": "signup", "url": "https://tavily.com/"}]}}
        payload, calls = call([http_error(429, json.dumps(envelope))], tavily.tavily_search, "x")
        self.assertEqual(len(calls), 1)
        self.assertEqual(payload, {"error": "cap reached", "error_code": "keyless_rate_limit",
                                   "recoverable": True, "retry_after_seconds": 60,
                                   "next_actions": [{"type": "signup",
                                                     "url": "https://tavily.com/"}]})

    def test_a_non_envelope_failure_keeps_the_house_envelope(self):
        payload, _ = call([http_error(404, "unsupported_endpoint")], tavily.tavily_crawl, "https://x")
        self.assertEqual(set(payload), {"error", "status", "url", "retryable"})
        self.assertEqual(payload["status"], 404)

    def test_a_network_failure_has_no_status(self):
        payload, _ = call([http_fakes.network_error("timed out")], tavily.tavily_search, "x")
        self.assertIsNone(payload["status"])
        self.assertIs(payload["retryable"], True)


if __name__ == "__main__":
    unittest.main()
