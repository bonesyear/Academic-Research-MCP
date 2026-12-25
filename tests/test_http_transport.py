"""Contract + property tests for the deep HTTP transport (academic_http).

Pins the NEW behavior: retry set, backoff, Retry-After, strict deadline, typed errors,
redaction invariant, shape passthrough, seam purity. urlopen is always stubbed.
Run: python -m unittest discover -s tests -t . -v   (vendored CPython 3.12)
"""
import email.message
import email.utils
import http.client
import io
import json
import random
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

from tests import http_fakes
from tests.http_fakes import FakeResponse, http_error, network_error

import academic_common
import academic_http
from academic_http import (
    DEFAULT_RETRY, HttpError, RetryPolicy, fetch, fetch_json, redact_url,
)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def run_with_clock(script, fn, *, deadline, cap=60, attempts=3):
    """script: (duration, outcome) pairs. The clock advances by min(duration, timeout).

    Builds the policy itself and injects it into fn, so assertions always describe
    the policy that was actually exercised.
    """
    policy = RetryPolicy(attempts=attempts, deadline=deadline)
    clock = FakeClock()
    calls = []

    def fake(req, timeout=None):
        calls.append({"url": req.full_url, "timeout": timeout, "elapsed_before": clock.now})
        duration, outcome = script[min(len(calls) - 1, len(script) - 1)]
        clock.now += min(duration, timeout)
        if isinstance(outcome, Exception):
            http_fakes.raise_outcome(outcome)
        return outcome

    with mock.patch("time.monotonic", clock.monotonic), \
         mock.patch("time.sleep", clock.sleep), \
         mock.patch("urllib.request.urlopen", fake):
        try:
            return fn(retry=policy, timeout=cap), None, calls, clock.now
        except HttpError as exc:
            return None, exc, calls, clock.now


def plain_call(script, fn):
    fake, calls = http_fakes.stub_urlopen(script)
    with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep") as slept:
        try:
            return fn(), None, calls, slept
        except HttpError as exc:
            return None, exc, calls, slept


def recorded_call(script, fn):
    """Like plain_call, but keeps the urllib Request so method and body are observable."""
    calls = []

    def fake(req, timeout=None):
        calls.append({"url": req.full_url, "method": req.get_method(), "data": req.data,
                      "headers": dict(req.headers), "timeout": timeout})
        item = script[min(len(calls) - 1, len(script) - 1)]
        if isinstance(item, Exception):
            http_fakes.raise_outcome(item)
        return item

    with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep") as slept:
        try:
            return fn(), None, calls, slept
        except HttpError as exc:
            return None, exc, calls, slept


def throttled_call(script, fn, *, deadline=1000, cap=60, attempts=3):
    """Clock-driven call that records method/body and every sleep, for host-spacing assertions."""
    policy = RetryPolicy(attempts=attempts, deadline=deadline)
    clock = FakeClock()
    calls, sleeps = [], []

    def fake(req, timeout=None):
        calls.append({"url": req.full_url, "method": req.get_method(), "data": req.data,
                      "timeout": timeout, "elapsed_before": clock.now})
        duration, outcome = script[min(len(calls) - 1, len(script) - 1)]
        clock.now += min(duration, timeout)
        if isinstance(outcome, Exception):
            http_fakes.raise_outcome(outcome)
        return outcome

    def sleep(seconds):
        sleeps.append(seconds)
        clock.now += seconds

    with mock.patch("time.monotonic", clock.monotonic), \
         mock.patch("time.sleep", sleep), \
         mock.patch("urllib.request.urlopen", fake):
        try:
            return fn(retry=policy, timeout=cap), None, calls, sleeps, clock.now
        except HttpError as exc:
            return None, exc, calls, sleeps, clock.now


class RetryContract(unittest.TestCase):
    def test_429_retries_then_raises_last_message(self):
        _, err, calls, _ = plain_call([http_error(429, "slow down")],
                                      lambda: fetch_json("https://u.test/x"))
        self.assertEqual(len(calls), 3)
        self.assertEqual(str(err), "HTTP 429: slow down")
        self.assertEqual(err.status, 429)
        self.assertTrue(err.retryable)

    def test_5xx_is_retryable(self):
        for code in (500, 502, 503, 504):
            with self.subTest(code=code):
                _, err, calls, _ = plain_call([http_error(code, "boom")],
                                              lambda: fetch_json("https://u.test/x"))
                self.assertEqual(len(calls), 3)
                self.assertTrue(err.retryable)

    def test_non_429_4xx_fails_fast(self):
        for code in (400, 401, 403, 404, 422):
            with self.subTest(code=code):
                _, err, calls, _ = plain_call([http_error(code, "nope")],
                                              lambda: fetch_json("https://u.test/x"))
                self.assertEqual(len(calls), 1)
                self.assertEqual(err.status, code)
                self.assertFalse(err.retryable)

    def test_network_error_is_retryable(self):
        _, err, calls, _ = plain_call([network_error("timed out")],
                                      lambda: fetch_json("https://u.test/x"))
        self.assertEqual(len(calls), 3)
        self.assertEqual(str(err), "Network error: timed out")
        self.assertIsNone(err.status)
        self.assertTrue(err.retryable)

    def test_timeout_is_retryable(self):
        _, err, calls, _ = plain_call([TimeoutError("timed out")],
                                      lambda: fetch_json("https://u.test/x"))
        self.assertEqual(len(calls), 3)
        self.assertTrue(err.retryable)

    def test_non_json_fails_fast_without_retry(self):
        _, err, calls, _ = plain_call([FakeResponse(b"<html>oops</html>", status=200)],
                                      lambda: fetch_json("https://u.test/x"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(str(err), "Upstream returned a non-JSON response")
        self.assertEqual(err.status, 200)
        self.assertFalse(err.retryable)

    def test_success_on_second_attempt(self):
        got, err, calls, _ = plain_call([http_error(503, "wait"), FakeResponse({"ok": True})],
                                        lambda: fetch_json("https://u.test/x"))
        self.assertIsNone(err)
        self.assertEqual(got, {"ok": True})
        self.assertEqual(len(calls), 2)

    def test_backoff_sequence_is_exponential(self):
        _, _, _, slept = plain_call([http_error(429, "x")], lambda: fetch_json("https://u.test/x"))
        self.assertEqual([c.args[0] for c in slept.call_args_list], [1, 2])

    def test_retry_after_header_is_honored(self):
        _, _, _, slept = plain_call([http_error(429, "x", headers={"Retry-After": "7"}),
                                     http_error(429, "x", headers={"Retry-After": "7"}),
                                     http_error(429, "x")],
                                    lambda: fetch_json("https://u.test/x"))
        self.assertEqual([c.args[0] for c in slept.call_args_list], [7, 7])

    def test_unparseable_retry_after_falls_back_to_backoff(self):
        _, _, _, slept = plain_call([http_error(429, "x", headers={"Retry-After": "Wed, 21 Oct"}),
                                     http_error(429, "x"), http_error(429, "x")],
                                    lambda: fetch_json("https://u.test/x"))
        self.assertEqual([c.args[0] for c in slept.call_args_list], [1, 2])

    def test_attempts_one_opts_out(self):
        _, err, calls, _ = plain_call([http_error(503, "x")],
                                      lambda: fetch_json("https://u.test/x", retry=RetryPolicy(attempts=1)))
        self.assertEqual(len(calls), 1)
        self.assertEqual(str(err), "HTTP 503: x")

    def test_custom_policy_is_used(self):
        policy = RetryPolicy(attempts=5, backoff_base=3.0, deadline=1000)
        _, _, calls, slept = plain_call([http_error(500, "x")],
                                        lambda: fetch_json("https://u.test/x", retry=policy))
        self.assertEqual(len(calls), 5)
        self.assertEqual([c.args[0] for c in slept.call_args_list], [1, 3, 9, 27])


class ShapePassthrough(unittest.TestCase):
    def test_dict(self):
        got, err, _, _ = plain_call([FakeResponse({"a": 1})], lambda: fetch_json("https://u.test/x"))
        self.assertIsNone(err)
        self.assertEqual(got, {"a": 1})

    def test_list_is_not_coerced(self):
        got, err, _, _ = plain_call([FakeResponse([{"c": 1}, {"c": 2}])],
                                    lambda: fetch_json("https://u.test/x"))
        self.assertIsNone(err)
        self.assertIsInstance(got, list)
        self.assertEqual(len(got), 2)

    def test_fetch_returns_bytes(self):
        got, err, _, _ = plain_call([FakeResponse(b"<xml/>")], lambda: fetch("https://u.test/x"))
        self.assertIsNone(err)
        self.assertEqual(got, b"<xml/>")

    def test_headers_merge_over_defaults(self):
        _, _, calls, _ = plain_call([FakeResponse({})],
                                    lambda: fetch_json("https://u.test/x",
                                                       headers={"Accept": "application/xml",
                                                                "Authorization": "Bearer t"}))
        self.assertEqual(calls[0]["headers"]["Accept"], "application/xml")
        self.assertEqual(calls[0]["headers"]["Authorization"], "Bearer t")
        self.assertIn("AcademicResearchMCP/1.0", calls[0]["headers"]["User-agent"])


class TypedErrorContract(unittest.TestCase):
    def test_is_runtime_error_subclass(self):
        self.assertTrue(issubclass(HttpError, RuntimeError))

    def test_str_is_message(self):
        exc = HttpError("HTTP 404: gone", status=404, url="https://u.test/x", retryable=False)
        self.assertEqual(str(exc), "HTTP 404: gone")
        self.assertEqual(exc.status, 404)
        self.assertEqual(exc.url, "https://u.test/x")
        self.assertFalse(exc.retryable)

    def test_failures_raise_not_return_dict(self):
        fake, _ = http_fakes.stub_urlopen([http_error(404, "x")])
        with mock.patch("urllib.request.urlopen", fake):
            with self.assertRaises(HttpError):
                fetch_json("https://u.test/x")

    def test_default_deadline_derives_from_gateway_timeout(self):
        self.assertEqual(DEFAULT_RETRY.deadline, 90.0)  # 0.75 * 120 from test env


class DeadlineInvariant(unittest.TestCase):
    def get(self, retry, timeout):
        return fetch_json("https://u.test/x", retry=retry, timeout=timeout)

    def test_retry_after_is_capped_by_remaining(self):
        _, err, calls, elapsed = run_with_clock(
            [(1, http_error(429, "x", headers={"Retry-After": "500"}))],
            self.get, deadline=10, cap=60)
        self.assertIn("Retry budget exhausted", str(err))
        self.assertLessEqual(elapsed, 10)
        self.assertEqual(len(calls), 1)

    def test_attempt_timeout_is_min_of_cap_and_remaining(self):
        _, _, calls, _ = run_with_clock([(50, http_error(503, "x")), (50, FakeResponse({}))],
                                        self.get, deadline=30, cap=10)
        self.assertEqual(calls[0]["timeout"], 10)
        self.assertAlmostEqual(calls[1]["timeout"], 10)

    def test_no_attempt_starts_after_deadline(self):
        _, err, calls, elapsed = run_with_clock([(100, http_error(503, "x"))],
                                                self.get, deadline=5, cap=60)
        self.assertIsNotNone(err)
        self.assertLessEqual(elapsed, 5)
        self.assertEqual(len(calls), 1)

    def test_property_random_sequences_never_overshoot_deadline(self):
        rng = random.Random(20261208)
        outcomes = [http_error(429, "r"), http_error(500, "b"), http_error(404, "n"),
                    network_error("dns"), FakeResponse({"ok": 1})]
        for trial in range(300):
            deadline = rng.uniform(1, 120)
            cap = rng.uniform(1, 90)
            attempts = rng.randint(1, 5)
            script = [(rng.uniform(0, 100), rng.choice(outcomes)) for _ in range(attempts)]
            _, err, calls, elapsed = run_with_clock(script, self.get, deadline=deadline,
                                                    cap=cap, attempts=attempts)
            with self.subTest(trial=trial):
                self.assertLessEqual(elapsed, deadline + 1e-9)
                self.assertLessEqual(len(calls), attempts)
                for call in calls:
                    self.assertGreater(call["timeout"], 0)
                    self.assertAlmostEqual(call["timeout"],
                                           min(cap, deadline - call["elapsed_before"]), places=6)


class RedactionInvariant(unittest.TestCase):
    def test_non_secret_query_is_preserved_byte_for_byte(self):
        url = "https://u.test/x?search=graphene&api_key=SECRETVALUE&page=2"
        self.assertEqual(redact_url(url),
                         "https://u.test/x?search=graphene&api_key=<REDACTED>&page=2")

    def test_param_names_are_case_insensitive(self):
        self.assertEqual(redact_url("https://u.test/x?RefreshToken=abc"),
                         "https://u.test/x?RefreshToken=<REDACTED>")

    def test_email_is_redacted(self):
        self.assertEqual(redact_url("https://u.test/x?email=a%40b.c"),
                         "https://u.test/x?email=<REDACTED>")

    def test_secret_in_response_body_is_scrubbed(self):
        _, err, _, _ = plain_call(
            [http_error(400, "bad refreshToken=SECRET1234567890")],
            lambda: fetch_json("https://u.test/x?refreshToken=SECRET1234567890"))
        self.assertNotIn("SECRET1234567890", str(err))
        self.assertNotIn("SECRET1234567890", err.url)

    def test_bearer_token_in_body_is_scrubbed(self):
        _, err, _, _ = plain_call(
            [http_error(401, "token ABCDEF0123456789 rejected")],
            lambda: fetch_json("https://u.test/x", headers={"Authorization": "Bearer ABCDEF0123456789"}))
        self.assertNotIn("ABCDEF0123456789", str(err))

    def test_api_key_header_value_is_scrubbed(self):
        _, err, _, _ = plain_call(
            [http_error(403, '{"error":"key S2KEY0123456789 is not valid"}')],
            lambda: fetch_json("https://u.test/x", headers={"x-api-key": "S2KEY0123456789"}))
        self.assertNotIn("S2KEY0123456789", str(err))

    def test_json_shaped_body_echo_is_scrubbed(self):
        _, err, _, _ = plain_call(
            [http_error(400, '{"error":"invalid_grant","refresh_token":"ABCDEF0123456789"}')],
            lambda: fetch_json("https://u.test/x"))
        self.assertNotIn("ABCDEF0123456789", str(err))
        self.assertIn("<REDACTED>", str(err))

    def test_property_no_secret_ever_leaks(self):
        """Two achievable invariants:
        A) a credential WE SENT never survives anywhere in the error (even bare in prose);
        B) a credential-shaped name=value / "name":"value" echo is scrubbed even if we never sent it.
        A bare unknown token in prose is not identifiable as a secret by any transport.
        """
        rng = random.Random(20261208)
        params = ["api_key", "refreshToken", "email", "token", "key", "access_token"]
        for trial in range(200):
            secret = "".join(rng.choice("abcdef0123456789") for _ in range(16))
            param = rng.choice(params)
            in_query = rng.random() < 0.7
            in_header = rng.random() < 0.5
            sent = in_query or in_header
            if sent and rng.random() < 0.5:
                body = f"upstream echoed {secret} back"
            elif rng.random() < 0.5:
                body = f"upstream said {param}={secret} invalid"
            else:
                body = '{"error":"invalid_grant","%s":"%s"}' % (param, secret)
            url = "https://u.test/x?q=keep"
            if in_query:
                url += f"&{param}={secret}"
            headers = {"Authorization": f"Bearer {secret}"} if in_header else None
            code = rng.choice([400, 401, 404, 500])
            _, err, _, _ = plain_call([http_error(code, body)],
                                      lambda: fetch_json(url, headers=headers))
            with self.subTest(trial=trial):
                self.assertIsNotNone(err)
                self.assertNotIn(secret, str(err))
                self.assertNotIn(secret, err.url)
                if in_query:
                    self.assertIn("q=keep", err.url)


class MethodAndBody(unittest.TestCase):
    def test_default_is_get_without_data(self):
        _, err, calls, _ = recorded_call([FakeResponse({"ok": 1})],
                                         lambda: fetch_json("https://u.test/x"))
        self.assertIsNone(err)
        self.assertEqual(calls[0]["method"], "GET")
        self.assertIsNone(calls[0]["data"])

    def test_dict_body_is_json_with_content_type(self):
        _, _, calls, _ = recorded_call(
            [FakeResponse({})],
            lambda: fetch_json("https://u.test/x", method="POST", body={"q": "x", "n": 2}))
        self.assertEqual(calls[0]["method"], "POST")
        self.assertEqual(json.loads(calls[0]["data"]), {"q": "x", "n": 2})
        self.assertEqual(calls[0]["headers"]["Content-type"], "application/json")

    def test_list_body_is_a_json_array(self):
        _, _, calls, _ = recorded_call(
            [FakeResponse({})],
            lambda: fetch_json("https://u.test/x", method="POST", body=[{"id": "a"}, {"id": "b"}]))
        self.assertEqual(json.loads(calls[0]["data"]), [{"id": "a"}, {"id": "b"}])

    def test_str_body_is_utf8_and_keeps_caller_content_type(self):
        _, _, calls, _ = recorded_call(
            [FakeResponse({})],
            lambda: fetch_json("https://u.test/x", method="POST", body="q=café",
                               headers={"Content-Type": "application/x-www-form-urlencoded"}))
        self.assertEqual(calls[0]["data"], "q=café".encode("utf-8"))
        self.assertEqual(calls[0]["headers"]["Content-type"], "application/x-www-form-urlencoded")

    def test_bytes_body_passes_through_untouched(self):
        raw = b'{"a":1}'
        _, _, calls, _ = recorded_call([FakeResponse({})],
                                       lambda: fetch("https://u.test/x", method="POST", body=raw))
        self.assertIs(calls[0]["data"], raw)

    def test_method_is_case_insensitive(self):
        _, _, calls, _ = recorded_call([FakeResponse({})],
                                       lambda: fetch_json("https://u.test/x", method="post", body={}))
        self.assertEqual(calls[0]["method"], "POST")

    def test_fetch_returns_bytes_for_post(self):
        got, err, _, _ = recorded_call([FakeResponse(b"<xml/>")],
                                       lambda: fetch("https://u.test/x", method="POST", body={"a": 1}))
        self.assertIsNone(err)
        self.assertEqual(got, b"<xml/>")

    def test_body_is_resent_on_every_attempt_of_an_idempotent_post(self):
        _, _, calls, _ = recorded_call([http_error(503, "x"), FakeResponse({})],
                                       lambda: fetch_json("https://u.test/x", method="POST",
                                                          body={"q": "x"}, idempotent=True))
        self.assertEqual(len(calls), 2)
        self.assertEqual(json.loads(calls[1]["data"]), {"q": "x"})


class IdempotencyRetry(unittest.TestCase):
    def test_post_429_is_not_retried(self):
        _, err, calls, slept = recorded_call(
            [http_error(429, "slow down")],
            lambda: fetch_json("https://u.test/x", method="POST", body={"q": "x"}))
        self.assertEqual(len(calls), 1)
        self.assertEqual(str(err), "HTTP 429: slow down")
        self.assertEqual(err.status, 429)
        self.assertFalse(err.retryable)
        self.assertEqual(slept.call_args_list, [])

    def test_post_5xx_is_not_retried(self):
        for code in (500, 502, 503):
            with self.subTest(code=code):
                _, err, calls, _ = recorded_call(
                    [http_error(code, "boom")],
                    lambda: fetch_json("https://u.test/x", method="POST", body={}))
                self.assertEqual(len(calls), 1)
                self.assertFalse(err.retryable)

    def test_post_network_error_is_not_retried(self):
        _, err, calls, _ = recorded_call(
            [network_error("timed out")],
            lambda: fetch_json("https://u.test/x", method="POST", body={}))
        self.assertEqual(len(calls), 1)
        self.assertEqual(str(err), "Network error: timed out")
        self.assertIsNone(err.status)
        self.assertFalse(err.retryable)

    def test_post_marked_idempotent_retries_like_get(self):
        _, err, calls, slept = recorded_call(
            [http_error(429, "x")],
            lambda: fetch_json("https://u.test/x", method="POST", body={}, idempotent=True))
        self.assertEqual(len(calls), 3)
        self.assertTrue(err.retryable)
        self.assertEqual([c.args[0] for c in slept.call_args_list], [1, 2])

    def test_post_marked_non_idempotent_never_retries(self):
        _, err, calls, _ = recorded_call(
            [http_error(503, "x")],
            lambda: fetch_json("https://u.test/x", method="POST", body={}, idempotent=False))
        self.assertEqual(len(calls), 1)
        self.assertFalse(err.retryable)

    def test_delete_defaults_to_no_retry(self):
        _, _, calls, _ = recorded_call([http_error(503, "x")],
                                       lambda: fetch_json("https://u.test/x", method="DELETE"))
        self.assertEqual(len(calls), 1)

    def test_head_and_options_stay_retryable(self):
        for method in ("HEAD", "OPTIONS"):
            with self.subTest(method=method):
                _, _, calls, _ = recorded_call(
                    [http_error(503, "x")],
                    lambda: fetch_json("https://u.test/x", method=method))
                self.assertEqual(len(calls), 3)

    def test_post_success_is_a_single_call(self):
        got, err, calls, _ = recorded_call(
            [FakeResponse({"ok": True})],
            lambda: fetch_json("https://u.test/x", method="POST", body={"q": "x"}))
        self.assertIsNone(err)
        self.assertEqual(got, {"ok": True})
        self.assertEqual(len(calls), 1)

    def test_post_non_json_fails_fast(self):
        _, err, calls, _ = recorded_call([FakeResponse(b"<html>")],
                                         lambda: fetch_json("https://u.test/x", method="POST", body={}))
        self.assertEqual(len(calls), 1)
        self.assertEqual(str(err), "Upstream returned a non-JSON response")


class HostThrottle(unittest.TestCase):
    def setUp(self):
        academic_http._NEXT_ALLOWED.clear()
        self.addCleanup(academic_http._NEXT_ALLOWED.clear)

    def rate(self, **kwargs):
        return mock.patch.dict(academic_http.HOST_RATES,
                               {"u.test": academic_http.HostRate(**kwargs)}, clear=True)

    def test_unknown_host_is_never_throttled(self):
        _, err, _, sleeps, _ = throttled_call([(0, FakeResponse({}))],
                                              lambda **kw: fetch_json("https://u.test/x", **kw))
        self.assertIsNone(err)
        self.assertEqual(sleeps, [])

    def test_declared_host_spacing_is_start_to_start(self):
        with self.rate(interval=0.5):
            fn = lambda **kw: fetch_json("https://u.test/x", **kw)
            throttled_call([(0, FakeResponse({}))], fn)
            _, err, calls, sleeps, _ = throttled_call([(0, FakeResponse({}))], fn)
        self.assertIsNone(err)
        self.assertEqual(sleeps, [0.5])
        self.assertEqual(calls[0]["elapsed_before"], 0.5)

    def test_adapter_declared_interval_throttles_an_unknown_host(self):
        fn = lambda **kw: fetch_json("https://u.test/x", min_interval=0.25, **kw)
        throttled_call([(0, FakeResponse({}))], fn)
        _, _, _, sleeps, _ = throttled_call([(0, FakeResponse({}))], fn)
        self.assertEqual(sleeps, [0.25])

    def test_adapter_can_only_tighten_the_table(self):
        with self.rate(interval=0.5):
            fn = lambda **kw: fetch_json("https://u.test/x", min_interval=0.1, **kw)
            throttled_call([(0, FakeResponse({}))], fn)
            _, _, _, sleeps, _ = throttled_call([(0, FakeResponse({}))], fn)
        self.assertEqual(sleeps, [0.5])

    def test_queue_wait_counts_against_the_deadline(self):
        with self.rate(interval=4.0):
            fn = lambda **kw: fetch_json("https://u.test/x", **kw)
            throttled_call([(0, FakeResponse({}))], fn, deadline=100)
            _, err, calls, sleeps, elapsed = throttled_call([(0, FakeResponse({}))], fn, deadline=10)
        self.assertIsNone(err)
        self.assertEqual(sleeps, [4.0])
        self.assertEqual(calls[0]["elapsed_before"], 4.0)
        self.assertAlmostEqual(calls[0]["timeout"], 6.0)
        self.assertLessEqual(elapsed, 10)

    def test_wait_longer_than_the_deadline_fails_without_a_request(self):
        with self.rate(interval=30.0):
            fn = lambda **kw: fetch_json("https://u.test/x", **kw)
            throttled_call([(0, FakeResponse({}))], fn, deadline=100)
            _, err, calls, sleeps, elapsed = throttled_call([(0, FakeResponse({}))], fn, deadline=5)
        self.assertEqual(calls, [])
        self.assertEqual(sleeps, [])
        self.assertIn("Throttle wait", str(err))
        self.assertIsNone(err.status)
        self.assertTrue(err.retryable)
        self.assertEqual(elapsed, 0.0)

    def test_gate_also_spaces_retry_attempts(self):
        with self.rate(interval=3.0):
            _, err, calls, sleeps, _ = throttled_call(
                [(0, http_error(503, "x"))], lambda **kw: fetch_json("https://u.test/x", **kw),
                deadline=100)
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [1, 2, 2, 1])
        self.assertEqual(str(err), "HTTP 503: x")

    def test_concurrent_claims_get_distinct_slots(self):
        # Fixed clock: consecutive real-clock calls can cross a microsecond tick and
        # turn exact waits 1.0 / 2.0 into 0.999998..., which is correct spacing.
        with self.rate(interval=1.0), mock.patch("academic_http.time.monotonic", return_value=100.0):
            waits = [academic_http._claim_slot("u.test", 1.0) for _ in range(3)]
        self.assertEqual(waits, [0.0, 1.0, 2.0])

    def test_parallel_threads_claim_non_overlapping_slots(self):
        import threading

        barrier = threading.Barrier(6)
        results = []
        lock = threading.Lock()

        def claim():
            barrier.wait()
            wait = academic_http._claim_slot("parallel.test", 0.5)
            with lock:
                results.append((time.monotonic() + wait, wait))

        with mock.patch("academic_http.time.monotonic", return_value=200.0):
            threads = [threading.Thread(target=claim) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
        # At fixed clock 200.0 all six start slots must be distinct 0.5s-spaced reservations.
        self.assertEqual(sorted(round(wait, 4) for _, wait in results),
                         [0.0, 0.5, 1.0, 1.5, 2.0, 2.5])


class JitterBackoff(unittest.TestCase):
    def test_ncbi_backoff_is_capped_then_jittered_within_25_percent(self):
        ncbi = academic_http.HostRate(0.334, backoff_cap=30.0, jitter=0.25)
        policy = RetryPolicy(attempts=8, backoff_base=2.0, deadline=10_000)
        for attempt in range(8):
            base = min(policy.backoff_base ** attempt, 30.0)
            for _ in range(50):
                delay = academic_http._backoff(policy, attempt, ncbi)
                self.assertGreaterEqual(delay, base * 0.75)
                self.assertLessEqual(delay, base * 1.25)

    def test_jitter_actually_varies(self):
        ncbi = academic_http.HostRate(0.334, backoff_cap=30.0, jitter=0.25)
        delays = {academic_http._backoff(RetryPolicy(), 3, ncbi) for _ in range(50)}
        self.assertGreater(len(delays), 1)

    def test_unthrottled_host_backoff_stays_exact(self):
        policy = RetryPolicy(attempts=5, backoff_base=3.0, deadline=1000)
        self.assertEqual([academic_http._backoff(policy, i, None) for i in range(4)], [1, 3, 9, 27])

    def test_retry_after_still_wins_over_jitter(self):
        with mock.patch.dict(academic_http.HOST_RATES,
                             {"u.test": academic_http.HostRate(0.0, backoff_cap=30.0, jitter=0.25)},
                             clear=True):
            _, _, _, slept = recorded_call([http_error(429, "x", headers={"Retry-After": "7"})],
                                           lambda: fetch_json("https://u.test/x"))
        self.assertEqual([c.args[0] for c in slept.call_args_list], [7, 7])


class PostBodyRedaction(unittest.TestCase):
    def test_json_body_secret_echoed_bare_is_scrubbed(self):
        _, err, _, _ = recorded_call(
            [http_error(400, "upstream echoed SECRETVALUE123456 back")],
            lambda: fetch_json("https://u.test/x", method="POST", body={"api_key": "SECRETVALUE123456"}))
        self.assertNotIn("SECRETVALUE123456", str(err))
        self.assertIn("<REDACTED>", str(err))

    def test_json_string_body_secret_is_scrubbed(self):
        _, err, _, _ = recorded_call(
            [http_error(400, "token ABCDEF0123456789 rejected")],
            lambda: fetch_json("https://u.test/x", method="POST", body='{"refresh_token":"ABCDEF0123456789"}'))
        self.assertNotIn("ABCDEF0123456789", str(err))

    def test_form_body_secret_is_scrubbed(self):
        _, err, _, _ = recorded_call(
            [http_error(400, "rejected SECRETFORMVALUE")],
            lambda: fetch_json("https://u.test/x", method="POST", body="q=x&token=SECRETFORMVALUE"))
        self.assertNotIn("SECRETFORMVALUE", str(err))

    def test_nested_json_body_secret_is_scrubbed(self):
        _, err, _, _ = recorded_call(
            [http_error(400, "bad NESTEDSECRET1234")],
            lambda: fetch_json("https://u.test/x", method="POST",
                               body={"ids": ["a"], "auth": {"access_token": "NESTEDSECRET1234"}}))
        self.assertNotIn("NESTEDSECRET1234", str(err))

    def test_network_reason_is_scrubbed(self):
        _, err, _, _ = recorded_call(
            [network_error("proxy refused token=SECRETNETVALUE1234")],
            lambda: fetch_json("https://u.test/x", method="POST", body={"token": "SECRETNETVALUE1234"}))
        self.assertNotIn("SECRETNETVALUE1234", str(err))

    def test_post_error_url_stays_redacted_and_typed(self):
        _, err, _, _ = recorded_call(
            [http_error(400, "x")],
            lambda: fetch_json("https://u.test/x?api_key=URLSECRET1234", method="POST", body={"q": "x"}))
        self.assertEqual(err.url, "https://u.test/x?api_key=<REDACTED>")
        self.assertEqual(err.status, 400)
        self.assertFalse(err.retryable)

    def test_property_no_body_secret_ever_leaks(self):
        rng = random.Random(20261212)
        shapes = ["dict", "json_str", "form_str", "nested", "bytes"]
        params = ["api_key", "refreshToken", "email", "token", "key", "access_token"]
        for trial in range(200):
            secret = "".join(rng.choice("abcdef0123456789") for _ in range(16))
            param = rng.choice(params)
            shape = rng.choice(shapes)
            if shape == "dict":
                body = {param: secret, "q": "keep"}
            elif shape == "json_str":
                body = json.dumps({param: secret})
            elif shape == "form_str":
                body = f"q=keep&{param}={secret}"
            elif shape == "nested":
                body = {"outer": [{param: secret}]}
            else:
                body = json.dumps({param: secret}).encode("utf-8")
            echo = rng.choice([f"upstream echoed {secret} back",
                               f"upstream said {param}={secret} invalid",
                               '{"error":"invalid_grant","%s":"%s"}' % (param, secret)])
            code = rng.choice([400, 401, 404, 500])
            _, err, _, _ = recorded_call(
                [http_error(code, echo)],
                lambda: fetch_json("https://u.test/x", method="POST", body=body))
            with self.subTest(trial=trial, shape=shape, param=param):
                self.assertIsNotNone(err)
                self.assertNotIn(secret, str(err))
                self.assertNotIn(secret, err.url)


class EnvelopeRedaction(unittest.TestCase):
    """Invariant A for an error the transport never raised (adapter projection / validation)."""

    def test_generic_exception_message_is_scrubbed(self):
        secret = "ENVELOPESECRET123456"

        def boom():
            plain_call([FakeResponse(b'{"ok":true}')],
                       lambda: fetch_json("https://u.test/x?api_key=" + secret))
            raise RuntimeError(f"upstream page rejected: {secret}")

        payload = academic_common._respond(boom)
        self.assertNotIn(secret, payload)
        self.assertIn("<REDACTED>", payload)

    def test_secrets_are_scoped_to_one_invocation(self):
        """A value sent by an earlier call must not be redacted out of an unrelated later error."""
        secret = "EARLIERSECRET123456"
        plain_call([FakeResponse(b'{"ok":true}')],
                   lambda: fetch_json("https://u.test/x?api_key=" + secret))

        def boom():
            raise RuntimeError(f"unrelated failure mentioning {secret}")

        self.assertIn(secret, academic_common._respond(boom))


class ResponseCap(unittest.TestCase):
    def test_oversized_body_is_refused_without_retrying(self):
        with mock.patch.object(academic_http, "MAX_BODY_BYTES", 16):
            _, err, calls, _ = plain_call([FakeResponse(b"x" * 64)],
                                          lambda: fetch_json("https://u.test/x"))
        self.assertIsNotNone(err)
        self.assertIn("exceeded", str(err))
        self.assertFalse(err.retryable)
        self.assertEqual(len(calls), 1)

    def test_body_at_the_cap_is_returned(self):
        with mock.patch.object(academic_http, "MAX_BODY_BYTES", 16):
            got, err, _, _ = plain_call([FakeResponse(b"x" * 16)],
                                        lambda: fetch("https://u.test/x"))
        self.assertIsNone(err)
        self.assertEqual(got, b"x" * 16)


class RedirectPolicy(unittest.TestCase):
    def _req(self):
        return urllib.request.Request("https://a.test/x", headers={
            "Authorization": "Bearer SECRET", "x-api-key": "KEYSECRET",
            "User-Agent": academic_http.USER_AGENT})

    def test_cross_host_drops_credentials_and_contact_email(self):
        new = academic_http._SafeRedirects().redirect_request(
            self._req(), None, 302, "Found", {"location": "https://b.test/y"}, "https://b.test/y")
        self.assertNotIn("Authorization", new.headers)
        self.assertNotIn("X-api-key", new.headers)
        self.assertEqual(new.headers["User-agent"], academic_http.USER_AGENT_NO_CONTACT)

    def test_same_host_keeps_them(self):
        new = academic_http._SafeRedirects().redirect_request(
            self._req(), None, 302, "Found", {"location": "https://a.test/y"}, "https://a.test/y")
        self.assertEqual(new.headers["Authorization"], "Bearer SECRET")
        self.assertEqual(new.headers["User-agent"], academic_http.USER_AGENT)

    def test_scheme_downgrade_strips_credentials(self):
        new = academic_http._SafeRedirects().redirect_request(
            self._req(), None, 302, "Found", {"location": "http://a.test/y"}, "http://a.test/y")
        self.assertNotIn("Authorization", new.headers)
        self.assertNotIn("X-api-key", new.headers)

    def test_cross_origin_strips_secret_query_params(self):
        new = academic_http._SafeRedirects().redirect_request(
            self._req(), None, 302, "Found", {}, "https://b.test/y?api_key=SECRET123&q=keep")
        self.assertNotIn("api_key", new.full_url)
        self.assertIn("q=keep", new.full_url)

    def test_chain_past_the_deadline_fails(self):
        with mock.patch.object(academic_http, "_DEADLINE_AT", 0.0):
            with self.assertRaises(academic_http.HttpError):
                academic_http._SafeRedirects().redirect_request(
                    self._req(), None, 302, "Found", {}, "https://a.test/y")


class RetryAfterDate(unittest.TestCase):
    """Retry-After may be seconds or an HTTP-date; both must bound the wait."""

    def test_http_date_is_honoured(self):
        when = email.utils.formatdate(time.time() + 7, usegmt=True)
        _, _, _, slept = recorded_call(
            [http_error(429, "x", headers={"Retry-After": when})],
            lambda: fetch_json("https://u.test/x"))
        delays = [c.args[0] for c in slept.call_args_list]
        self.assertEqual(len(delays), 2)
        self.assertTrue(all(6.0 <= delay <= 8.0 for delay in delays), delays)

    def test_unparseable_value_falls_back_to_backoff(self):
        _, _, _, slept = recorded_call(
            [http_error(429, "x", headers={"Retry-After": "soon"})],
            lambda: fetch_json("https://u.test/x"))
        self.assertEqual([c.args[0] for c in slept.call_args_list], [1, 2])


class RejectScrubbing(unittest.TestCase):
    """A reject() predicate reads the raw body, so its message can echo a credential we sent."""

    def test_reject_message_is_scrubbed(self):
        secret = "REJECTSECRET1234567"
        _, err, _, _ = plain_call(
            [FakeResponse(b"<ERROR>bad key</ERROR>")],
            lambda: fetch_json("https://u.test/x?api_key=" + secret,
                               reject=lambda body: "upstream said key " + secret))
        self.assertIsNotNone(err)
        self.assertNotIn(secret, str(err))
        self.assertIn("<REDACTED>", str(err))


class RejectedResponse(unittest.TestCase):
    """A 200 body the caller rejects is retried like a 5xx; the caller owns only the predicate."""

    def test_accepted_body_is_returned_untouched(self):
        got, err, calls, _ = plain_call(
            [FakeResponse(b"<ok/>")],
            lambda: fetch("https://u.test/x", reject=lambda body: None))
        self.assertIsNone(err)
        self.assertEqual(got, b"<ok/>")
        self.assertEqual(len(calls), 1)

    def test_predicate_sees_the_raw_body(self):
        seen = []
        plain_call([FakeResponse(b"<ERROR>boom</ERROR>")],
                   lambda: fetch("https://u.test/x", reject=lambda body: seen.append(body) or None))
        self.assertEqual(seen, [b"<ERROR>boom</ERROR>"])

    def test_rejection_retries_then_raises_a_typed_error(self):
        _, err, calls, _ = plain_call(
            [FakeResponse(b"<ERROR>boom</ERROR>")],
            lambda: fetch("https://u.test/x", reject=lambda body: "NCBI API Error: boom"))
        self.assertEqual(len(calls), 3)
        self.assertEqual(err.status, 200)
        self.assertTrue(err.retryable)
        self.assertIn("NCBI API Error: boom", str(err))

    def test_a_later_accepted_body_stops_the_retries(self):
        bodies = [b"<ERROR>boom</ERROR>", b"<ok/>"]
        got, err, calls, _ = plain_call(
            [FakeResponse(body) for body in bodies],
            lambda: fetch("https://u.test/x",
                          reject=lambda body: None if body == b"<ok/>" else "NCBI API Error: boom"))
        self.assertIsNone(err)
        self.assertEqual(got, b"<ok/>")
        self.assertEqual(len(calls), 2)

    def test_last_attempt_raises_without_another_request(self):
        _, err, calls, _ = plain_call(
            [FakeResponse(b"<ERROR>boom</ERROR>")],
            lambda: fetch("https://u.test/x", retry=RetryPolicy(attempts=1),
                          reject=lambda body: "NCBI API Error: boom"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(str(err), "NCBI API Error: boom")

    def test_non_idempotent_post_is_never_retried_after_a_rejection(self):
        _, err, calls, _ = plain_call(
            [FakeResponse(b"<ERROR>boom</ERROR>")],
            lambda: fetch("https://u.test/x", method="POST", body={"q": "x"},
                          reject=lambda body: "NCBI API Error: boom"))
        self.assertEqual(len(calls), 1)
        self.assertFalse(err.retryable)

    def test_rejection_backoff_counts_against_the_deadline(self):
        _, err, calls, _ = run_with_clock(
            [(0, FakeResponse(b"<ERROR>boom</ERROR>"))],
            lambda retry, timeout: fetch("https://u.test/x", retry=retry, timeout=timeout,
                                         reject=lambda body: "NCBI API Error: boom"),
            deadline=2)
        self.assertEqual(len(calls), 2)
        self.assertIn("Retry budget exhausted", str(err))


class SeamAndIdentity(unittest.TestCase):
    """Fresh-interpreter checks: no cross-test pollution of module globals."""

    def run_py(self, code, env=None):
        import os
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        full = dict(os.environ)
        full.update(env or {})
        proc = subprocess.run([sys.executable, "-c", code], cwd=str(root), env=full,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        return proc.stdout.strip()

    def test_import_does_not_pull_gateway_or_mcp(self):
        out = self.run_py(
            "import sys; sys.path.insert(0, 'servers'); import academic_http; "
            "print(any(m == 'mcp' or m.startswith('mcp.') for m in sys.modules), "
            "'academic_research_mcp_server' in sys.modules, 'academic_routing' in sys.modules)")
        self.assertEqual(out, "False False False")

    def test_contact_email_resolution_order(self):
        code = ("import sys; sys.path.insert(0, 'servers'); import academic_http as h; "
                "print(h.CONTACT_EMAIL, '|', h.USER_AGENT)")
        out = self.run_py(code, {"ACADEMIC_CONTACT_EMAIL": "canonical@x.test",
                                 "UNPAYWALL_EMAIL": "legacy1@x.test",
                                 "OPENALEX_DEFAULT_EMAIL": "legacy2@x.test"})
        self.assertEqual(out, "canonical@x.test | AcademicResearchMCP/1.0 (mailto:canonical@x.test)")
        out = self.run_py(code, {"ACADEMIC_CONTACT_EMAIL": "", "UNPAYWALL_EMAIL": "legacy1@x.test",
                                 "OPENALEX_DEFAULT_EMAIL": "legacy2@x.test"})
        self.assertEqual(out, "legacy1@x.test | AcademicResearchMCP/1.0 (mailto:legacy1@x.test)")
        out = self.run_py(code, {"ACADEMIC_CONTACT_EMAIL": "", "UNPAYWALL_EMAIL": "",
                                 "OPENALEX_DEFAULT_EMAIL": "legacy2@x.test"})
        self.assertEqual(out, "legacy2@x.test | AcademicResearchMCP/1.0 (mailto:legacy2@x.test)")

    def test_no_email_means_no_mailto_and_no_hardcoded_default(self):
        out = self.run_py(
            "import sys; sys.path.insert(0, 'servers'); import academic_http as h; "
            "print(repr(h.CONTACT_EMAIL), '|', h.USER_AGENT)",
            {"ACADEMIC_CONTACT_EMAIL": "", "UNPAYWALL_EMAIL": "", "OPENALEX_DEFAULT_EMAIL": ""})
        self.assertEqual(out, "'' | AcademicResearchMCP/1.0")

    def test_deadline_derives_from_gateway_call_timeout(self):
        out = self.run_py(
            "import sys; sys.path.insert(0, 'servers'); import academic_http as h; "
            "print(h.DEFAULT_RETRY.deadline)",
            {"ACADEMIC_GATEWAY_CALL_TIMEOUT": "300", "ACADEMIC_HTTP_DEADLINE": ""})
        self.assertEqual(out, "225.0")

    def test_deadline_override_wins(self):
        out = self.run_py(
            "import sys; sys.path.insert(0, 'servers'); import academic_http as h; "
            "print(h.DEFAULT_RETRY.deadline)",
            {"ACADEMIC_GATEWAY_CALL_TIMEOUT": "300", "ACADEMIC_HTTP_DEADLINE": "42"})
        self.assertEqual(out, "42.0")

    def test_declared_host_rates_follow_the_credential_env(self):
        code = ("import sys; sys.path.insert(0, 'servers'); import academic_http as h; "
                "print(h.HOST_RATES['eutils.ncbi.nlm.nih.gov'].interval, "
                "h.HOST_RATES['pmc.ncbi.nlm.nih.gov'].interval, "
                "h.HOST_RATES['api.semanticscholar.org'].interval)")
        self.assertEqual(self.run_py(code, {"NCBI_API_KEY": "", "SEMANTIC_SCHOLAR_API_KEY": ""}),
                         "0.334 0.334 5.0")
        self.assertEqual(self.run_py(code, {"NCBI_API_KEY": "k", "SEMANTIC_SCHOLAR_API_KEY": "k"}),
                         "0.1 0.1 2.0")


class InvariantRedactionRegressions(unittest.TestCase):
    def test_percent_encoded_secret_echo_in_plain_prose_is_scrubbed(self):
        secret = "tok+xyz/789=="
        encoded = urllib.parse.quote(secret, safe="")
        body = f"upstream rejected value {encoded} during parse"
        with mock.patch("urllib.request.urlopen", side_effect=http_error(400, body)), \
             mock.patch("time.sleep"):
            out = academic_common._respond(
                lambda: fetch_json(f"https://u.test/x?api_key={urllib.parse.quote(secret, safe='')}"))
        self.assertNotIn(secret, out)
        self.assertNotIn(encoded, out)
        self.assertNotIn(urllib.parse.quote_plus(secret), out)
        self.assertIn("<REDACTED>", out)

    def test_quoted_secret_echo_keeps_no_tail_and_supports_compact_camel_names(self):
        cases = [
            ('{"accessToken": "leak_me_at123"}', "leak_me_at123"),
            ('{"auth_token": "leak_me_at456"}', "leak_me_at456"),
            ('{"clientSecret": "leak_me_cs789"}', "leak_me_cs789"),
            ('{"id_token": "leak_me_id111"}', "leak_me_id111"),
            ("api%5Fkey=leak_me_enc02", "leak_me_enc02"),
            ('{"password": "my secret pass"}', "secret pass"),
            ('{"api_key": "abc,def,ghi"}', "def,ghi"),
            ("token='quoted tail pass'", "tail pass"),
        ]
        for text, fragment in cases:
            with self.subTest(text=text):
                scrubbed = academic_http._scrub(text, set())
                self.assertNotIn(fragment, scrubbed)
                self.assertIn("<REDACTED>", scrubbed)

    def test_percent_encoded_query_key_and_camel_query_key_redacted_and_collected(self):
        self.assertEqual(redact_url("https://u.test/x?api%5Fkey=SECRET99&ok=1"),
                         "https://u.test/x?api%5Fkey=<REDACTED>&ok=1")
        self.assertEqual(redact_url("https://u.test/x?accessToken=CAMELSECRET1"),
                         "https://u.test/x?accessToken=<REDACTED>")
        secret = "CAMELBODYSECRET77"
        _, err, _, _ = plain_call(
            [http_error(400, f"upstream echoed {secret} in prose")],
            lambda: fetch_json("https://u.test/x", method="POST", body={"accessToken": secret}))
        self.assertIsNotNone(err)
        self.assertNotIn(secret, str(err))

    def test_respond_scrubs_http_error_message_and_url_against_sent_secrets(self):
        secret = "respond+secret/99=="

        def boom():
            plain_call([http_error(400, "bad")],
                       lambda: fetch_json(f"https://u.test/x?api_key={urllib.parse.quote(secret, safe='')}"))
            raise HttpError(f"projection failed for {secret} ({urllib.parse.quote(secret, safe='')})",
                            status=400, url=f"https://u.test/x?api_key={secret}", retryable=False)

        out = academic_common._respond(boom)
        self.assertNotIn(secret, out)
        self.assertNotIn(urllib.parse.quote(secret, safe=""), out)
        self.assertIn("<REDACTED>", out)
        self.assertIn('"status": 400', out)


class TransportRetryRegressions(unittest.TestCase):
    def test_out_of_range_retry_after_falls_back_to_backoff_and_keeps_429_envelope(self):
        for raw in ("Wed, 01 Jan 10000 00:00:00 GMT", "9" * 400):
            with self.subTest(raw=raw[:20]):
                script = [http_error(429, "slow down", headers={"Retry-After": raw})]
                _, err, _, slept = plain_call(script, lambda: fetch_json("https://u.test/x"))
                self.assertIsNotNone(err)
                self.assertEqual(err.status, 429)
                self.assertTrue(err.retryable)
                self.assertEqual([c.args[0] for c in slept.call_args_list], [1, 2])

    def test_retry_after_overflow_http_date_is_robust_to_weird_values(self):
        self.assertIsNone(academic_http._retry_after({"Retry-After": "Wed, 01 Jan 10000 00:00:00 GMT"}))
        self.assertIsNone(academic_http._retry_after({"Retry-After": "9" * 400}))

    def test_incomplete_read_is_retried_and_returns_typed_envelope(self):
        class TruncatedResp(FakeResponse):
            def __enter__(self):
                return self
            def read(self, n=-1):
                raise http.client.IncompleteRead(b"part", 100)

        ok = FakeResponse(b'{"ok": true}')
        fake, calls = http_fakes.stub_urlopen([TruncatedResp(b""), ok])
        with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep"):
            data = fetch("https://u.test/x")
        self.assertEqual(json.loads(data), {"ok": True})
        self.assertEqual(len(calls), 2)

        fake, calls = http_fakes.stub_urlopen([TruncatedResp(b"")])
        with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep"):
            out = academic_common._respond(
                lambda: fetch_json("https://u.test/x",
                                   retry=RetryPolicy(attempts=2, backoff_base=0.01, deadline=30)))
        payload = json.loads(out)
        self.assertEqual(len(calls), 2)
        self.assertIsNone(payload["status"])
        self.assertTrue(payload["retryable"])
        self.assertIn("Network error", payload["error"])

    def test_connection_reset_and_http_error_body_read_error_are_typed_and_retryable(self):
        class ResetResp(FakeResponse):
            def read(self, n=-1):
                raise ConnectionResetError("peer reset with token=BODYRESETSECRET")

        secret = "BODYRESETSECRET"
        fake, calls = http_fakes.stub_urlopen([ResetResp(b"")])
        with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep"):
            with self.assertRaises(HttpError) as ctx:
                fetch("https://u.test/x?api_key=" + secret)
        self.assertIsNone(ctx.exception.status)
        self.assertTrue(ctx.exception.retryable)
        self.assertNotIn(secret, str(ctx.exception))

        broken_fp = io.BytesIO(b"err")
        orig_read = broken_fp.read
        def fail_read(n=-1):
            raise http.client.IncompleteRead(b"", 10)
        broken_fp.read = fail_read
        http_err = urllib.error.HTTPError("https://u.test/x", 503, "err", {}, broken_fp)
        fake, calls = http_fakes.stub_urlopen([http_err])
        with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep"):
            with self.assertRaises(HttpError) as ctx:
                fetch("https://u.test/x", retry=RetryPolicy(attempts=2, backoff_base=0.01, deadline=30))
        self.assertEqual(len(calls), 2)
        self.assertIsNone(ctx.exception.status)
        self.assertTrue(ctx.exception.retryable)

    def test_rejected_throttle_call_reserves_no_phantom_slot(self):
        with mock.patch.dict(academic_http.HOST_RATES,
                             {"u.test": academic_http.HostRate(30.0)}, clear=True):
            academic_http._NEXT_ALLOWED.clear()
            self.addCleanup(academic_http._NEXT_ALLOWED.clear)
            throttled_call([(0, FakeResponse({}))], lambda **kw: fetch_json("https://u.test/x", **kw),
                           deadline=100)
            after_first = academic_http._NEXT_ALLOWED["u.test"]
            _, err, calls, sleeps, _ = throttled_call(
                [(0, FakeResponse({}))], lambda **kw: fetch_json("https://u.test/x", **kw), deadline=5)
            self.assertIsNotNone(err)
            self.assertEqual(calls, [])
            self.assertEqual(academic_http._NEXT_ALLOWED["u.test"], after_first)
            # Another short-deadline caller is likewise rejected without compounding the next slot.
            throttled_call([(0, FakeResponse({}))], lambda **kw: fetch_json("https://u.test/x", **kw),
                           deadline=5)
            self.assertEqual(academic_http._NEXT_ALLOWED["u.test"], after_first)


class _RedirectResponse:
    def __init__(self, code, location=None, body=b""):
        self.code = code
        self.status = code
        self.msg = "Found" if code in (301, 302, 303, 307, 308) else "OK"
        self.headers = email.message.Message()
        if location is not None:
            self.headers["Location"] = location
        self._body = body
        self.read_args = []
        self.closed = False

    def info(self):
        return self.headers

    def geturl(self):
        return "https://a.test/start"

    def read(self, n=-1):
        self.read_args.append(n)
        if n is None or n < 0:
            out, self._body = self._body, b""
        else:
            out, self._body = self._body[:n], self._body[n:]
        return out

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class _ScriptedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, hops):
        super().__init__()
        self.hops = hops  # list of (req_full_url, dict_headers, response_obj)
        self.seen = []

    def https_open(self, req):
        self.seen.append((req.full_url, dict(req.headers)))
        item = self.hops[min(len(self.seen) - 1, len(self.hops) - 1)]
        resp = item(req) if callable(item) else item
        return resp


class RedirectChainEndToEnd(unittest.TestCase):
    def _opener(self, handler):
        # Same composition academic_http installs at import time (build_opener(_SafeRedirects())),
        # only HTTPSHandler is replaced by a scripted transport — never touches network.
        return urllib.request.build_opener(academic_http._SafeRedirects(), handler,
                                          urllib.request.ProxyHandler({}))

    def test_real_opener_follows_redirect_with_bounded_drain_and_cross_origin_scrub(self):
        r1 = _RedirectResponse(302, location="https://b.test/landing?x=1",
                               body=b"z" * (1024 * 1024))
        r2 = _RedirectResponse(200, body=b'{"ok":true}')
        handler = _ScriptedHTTPSHandler([r1, r2])
        opener = self._opener(handler)
        with mock.patch("urllib.request.urlopen", opener.open):
            got = fetch("https://a.test/start?api_key=QUERYSECRET9&keep=1",
                        headers={"X-API-Key": "HEADERSECRET9"},
                        retry=RetryPolicy(attempts=1, deadline=30))
        self.assertEqual(got, b'{"ok":true}')
        self.assertEqual(len(handler.seen), 2)
        self.assertIn("api_key=QUERYSECRET9", handler.seen[0][0])
        self.assertNotIn("api_key", handler.seen[1][0])
        self.assertIn("x=1", handler.seen[1][0])
        hop2_headers = {k.lower(): v for k, v in handler.seen[1][1].items()}
        self.assertNotIn("x-api-key", hop2_headers)
        self.assertNotIn("mailto:", hop2_headers.get("user-agent", ""))
        # stdlib's drain calls fp.read() with no args; our wrapper must pass a finite cap.
        self.assertTrue(r1.read_args, "redirect body was not drained")
        self.assertTrue(all(0 <= n <= academic_http.MAX_BODY_BYTES + 1 for n in r1.read_args), r1.read_args)
        self.assertTrue(r1.closed)

    def test_deadline_expiry_during_redirect_closes_body_and_raises_typed_error(self):
        r1 = _RedirectResponse(302, location="https://b.test/next", body=b"redirect body")
        clock = [1000.0]

        def slow_hop(req):
            clock[0] += 100.0  # response arrives after the 30s call deadline has elapsed
            return r1

        handler = _ScriptedHTTPSHandler([slow_hop, _RedirectResponse(200, body=b"should not fetch")])
        opener = self._opener(handler)
        with mock.patch("time.monotonic", lambda: clock[0]), \
             mock.patch("urllib.request.urlopen", opener.open):
            with self.assertRaises(HttpError) as ctx:
                fetch("https://a.test/start", retry=RetryPolicy(attempts=1, deadline=30))
        self.assertEqual(len(handler.seen), 1)
        self.assertTrue(r1.closed)
        self.assertEqual(ctx.exception.status, 302)


if __name__ == "__main__":
    unittest.main()