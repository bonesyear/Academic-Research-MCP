"""Regression tests for bugs found during the 1.1.0 full review and live-credential audit.

Covers:
- Python 3.10 grammar compatibility of every shipped server module
- MLA trailing-period double-dot bug and 3.12-only f-string backslash syntax
- Contact email injection from the store into every known backend + stale-guard scope
- Online credential check honouring process env credentials and used_overrides accuracy
- Form-save validation parity with apply_import (control chars, email format, no echo)
- Safe env float parsing and clean load_backend_specs errors on bad config paths/shapes
- Thread-local HTTP redirect deadline and redaction sets under concurrent tool calls
- OpenAIRE non-numeric / null expires_in fallback, OpenCitations DOI normalization,
  and OpenAlex per_page/page bounds
"""
import ast
import http.client
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

import academic_credentials as creds
import academic_http
import academic_research_mcp_server as gw_mod
import academic_setup as setup
import openaire_mcp_server
import opencitations_mcp_server
import openalex_mcp_server
import pubmed_mcp_server
from academic_http import HttpError

ROOT = Path(__file__).resolve().parent.parent


class StoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / ".academic-research"
        patcher = mock.patch.multiple(creds, STORE_DIR=root, STORE_PATH=root / "credentials.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)


class Python310SyntaxTest(unittest.TestCase):
    def test_all_server_modules_parse_under_python310_grammar(self):
        for path in sorted((ROOT / "servers").glob("*.py")):
            with self.subTest(module=path.name):
                source = path.read_text(encoding="utf-8")
                ast.parse(source, filename=str(path), feature_version=(3, 10))


class MlaCitationTest(unittest.TestCase):
    def test_mla_strips_trailing_period_without_double_dot(self):
        article = {"title": "Scalable spectrometry.", "authors": []}
        self.assertEqual(pubmed_mcp_server._format_mla(article), '"Scalable spectrometry."')

    def test_mla_adds_period_when_title_has_none_and_strips_space(self):
        self.assertEqual(
            pubmed_mcp_server._format_mla({"title": "No period  ", "authors": []}),
            '"No period."',
        )


class ContactEmailOverlayTest(StoreCase):
    def test_stored_contact_email_reaches_all_known_backends(self):
        creds.save({"ACADEMIC_CONTACT_EMAIL": "me@example.org", "NCBI_API_KEY": "ncbi-k"})
        self.assertEqual(creds.resolve_env("crossref"),
                         {"ACADEMIC_CONTACT_EMAIL": "me@example.org"})
        self.assertEqual(creds.resolve_env("pubmed"),
                         {"NCBI_API_KEY": "ncbi-k", "ACADEMIC_CONTACT_EMAIL": "me@example.org"})
        self.assertEqual(creds.resolve_env("datacite"),
                         {"ACADEMIC_CONTACT_EMAIL": "me@example.org"})
        self.assertEqual(creds.resolve_env("unpaywall"),
                         {"ACADEMIC_CONTACT_EMAIL": "me@example.org"})

    def test_blank_email_not_forwarded_and_unknown_backend_still_empty(self):
        creds.save({"ACADEMIC_CONTACT_EMAIL": "   "})
        self.assertEqual(creds.resolve_env("crossref"), {})
        creds.save({"ACADEMIC_CONTACT_EMAIL": "me@example.org"})
        self.assertEqual(creds.resolve_env("unknown-backend"), {})

    def test_stale_guard_ignores_shared_email_on_non_email_backends(self):
        gw = gw_mod.AcademicGateway({name: {"command": "x"} for name in gw_mod.BACKENDS})
        gw.started_credentials["tavily"] = frozenset({"TAVILY_API_KEY"})
        with mock.patch.object(creds, "load", return_value={
                "TAVILY_API_KEY": "tk", "ACADEMIC_CONTACT_EMAIL": "new@example.org"}):
            self.assertEqual(gw._stale_credentials("tavily", "tavily_search"), ())

    def test_stale_guard_still_flags_unpaywall_email_and_declared_keys(self):
        gw = gw_mod.AcademicGateway({name: {"command": "x"} for name in gw_mod.BACKENDS})
        gw.started_credentials["unpaywall"] = frozenset()
        with mock.patch.object(creds, "load", return_value={"ACADEMIC_CONTACT_EMAIL": "u@example.org"}):
            self.assertEqual(gw._stale_credentials("unpaywall", "unpaywall_lookup"),
                             ("ACADEMIC_CONTACT_EMAIL",))
        gw.started_credentials["tavily"] = frozenset()
        with mock.patch.object(creds, "load", return_value={
                "TAVILY_API_KEY": "tk", "ACADEMIC_CONTACT_EMAIL": "u@example.org"}):
            self.assertEqual(gw._stale_credentials("tavily", "tavily_crawl"), ("TAVILY_API_KEY",))


class OnlineCheckEnvTest(StoreCase):
    def test_env_credentials_are_checked_when_store_is_empty(self):
        seen = []

        def prober(backend, value, timeout):
            seen.append((backend, value))
            return b"{}"

        with mock.patch.dict(os.environ, {"CORE_API_KEY": "env-core-key"}, clear=True):
            report = creds.check_credentials(prober=prober)
        self.assertIn(("core", "env-core-key"), seen)
        rows = {r["backend"]: r["state"] for r in report["rows"]}
        self.assertEqual(rows["core"], "ok")
        self.assertFalse(report["used_overrides"])

    def test_used_overrides_false_for_whitespace_only_overrides(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            report = creds.check_credentials(overrides={"CORE_API_KEY": "   "}, prober=lambda *a: b"{}")
        self.assertFalse(report["used_overrides"])


class FormSaveValidationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / ".academic-research"
        patcher = mock.patch.multiple(creds, STORE_DIR=root, STORE_PATH=root / "credentials.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.server = setup.SetupServer(0, token="tok")
        self.addCleanup(self.server.server_close)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.thread.join(timeout=5)

    def post(self, **fields):
        fields = {"token": "tok", **fields}
        body = urllib.parse.urlencode(fields)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("POST", "/", body=body,
                         headers={"Content-Type": "application/x-www-form-urlencoded"})
            resp = conn.getresponse()
            return resp.status, resp.read().decode("utf-8")
        finally:
            conn.close()

    def test_bad_email_rejected_atomically_and_token_kept(self):
        creds.save({"SERPER_API_KEY": "keep"})
        status, page = self.post(ACADEMIC_CONTACT_EMAIL="not-an-email", SERPER_API_KEY="new")
        self.assertEqual(status, 400)
        self.assertEqual(creds.load(), {"SERPER_API_KEY": "keep"})
        self.assertNotIn("not-an-email", page)
        # Token still valid: a subsequent good save succeeds on the same server.
        status, _ = self.post(SERPER_API_KEY="new")
        self.assertEqual(status, 200)
        self.assertEqual(creds.load()["SERPER_API_KEY"], "new")

    def test_control_chars_in_key_rejected_without_echo(self):
        evil = "abc\r\nX-Injected: 1"
        status, page = self.post(CORE_API_KEY=evil)
        self.assertEqual(status, 400)
        self.assertEqual(creds.load(), {})
        self.assertNotIn("X-Injected", page)


class EnvAndConfigRobustnessTest(unittest.TestCase):
    def test_positive_env_float_fallbacks(self):
        for bad in ("", "abc", "-5", "0", "nan", "inf", None):
            with mock.patch.dict(os.environ, {}, clear=True):
                if bad is not None:
                    os.environ["X_TIMEOUT"] = bad
                self.assertEqual(gw_mod._positive_env_float("X_TIMEOUT", 60), 60.0)
        with mock.patch.dict(os.environ, {"X_TIMEOUT": " 12.5 "}, clear=True):
            self.assertEqual(gw_mod._positive_env_float("X_TIMEOUT", 60), 12.5)

    def test_transport_env_parse_survives_bad_strings_in_fresh_process(self):
        code = (
            "import sys; sys.path.insert(0, 'servers'); import academic_http as h; "
            "assert h.PER_ATTEMPT_TIMEOUT == 60.0, h.PER_ATTEMPT_TIMEOUT; "
            "assert h.DEFAULT_RETRY.deadline == 90.0, h.DEFAULT_RETRY.deadline"
        )
        env = dict(os.environ, ACADEMIC_TIMEOUT="abc", ACADEMIC_HTTP_DEADLINE="oops",
                   ACADEMIC_GATEWAY_CALL_TIMEOUT="")
        subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True, timeout=30)

    def test_load_backend_specs_raises_runtime_error_on_bad_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(gw_mod, "CONFIG_PATH", root):
                with self.assertRaises(RuntimeError):
                    gw_mod.load_backend_specs()
            bad = root / "bad.json"
            for content in ('{"mcpServers": [1]}', '["not-an-object"]', '{broken'):
                bad.write_text(content, encoding="utf-8")
                with mock.patch.object(gw_mod, "CONFIG_PATH", bad):
                    with self.assertRaises(RuntimeError):
                        gw_mod.load_backend_specs()


class HttpThreadIsolationTest(unittest.TestCase):
    def test_sent_secrets_and_begin_call_are_thread_local(self):
        ready = threading.Event()
        proceed = threading.Event()
        results = {}

        def worker(name, secret, out):
            academic_http.begin_call()
            academic_http._sent_secrets().add(secret)
            if name == "a":
                ready.set()
                proceed.wait(timeout=5)
            else:
                ready.wait(timeout=5)
            results[name] = academic_http.scrub_error(f"failure containing {secret}")
            if name == "b":
                proceed.set()

        ta = threading.Thread(target=worker, args=("a", "secret-A-xyz", results))
        tb = threading.Thread(target=worker, args=("b", "secret-B-xyz", results))
        ta.start()
        tb.start()
        ta.join(timeout=5)
        tb.join(timeout=5)
        self.assertNotIn("secret-A-xyz", results["a"])
        self.assertNotIn("secret-B-xyz", results["b"])
        self.assertEqual(results["a"], "failure containing <REDACTED>")
        self.assertEqual(results["b"], "failure containing <REDACTED>")

    def test_redirect_deadline_is_thread_local_and_cleaned_after_fetch(self):
        self.assertIsNone(getattr(academic_http._LOCAL, "deadline_at", None))
        results = {}
        barrier = threading.Barrier(2)

        def check(name, offset):
            academic_http._LOCAL.deadline_at = time.monotonic() + offset
            barrier.wait(timeout=5)
            req = urllib.request.Request("https://a.test/x")
            try:
                out = academic_http._SafeRedirects().redirect_request(
                    req, None, 302, "Found", {}, "https://a.test/y")
                results[name] = "ok" if out is not None else "none"
            except HttpError:
                results[name] = "deadline"
            finally:
                academic_http._LOCAL.deadline_at = None

        t1 = threading.Thread(target=check, args=("expired", -100))
        t2 = threading.Thread(target=check, args=("valid", 100))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        self.assertEqual(results, {"expired": "deadline", "valid": "ok"})


class AdapterEdgeCasesTest(unittest.TestCase):
    def setUp(self):
        self._old_access = dict(openaire_mcp_server._OPENAIRE_ACCESS)
        self.addCleanup(self._restore_access)
        openaire_mcp_server._OPENAIRE_ACCESS.update({"token": "", "expires_at": 0})

    def _restore_access(self):
        openaire_mcp_server._OPENAIRE_ACCESS.clear()
        openaire_mcp_server._OPENAIRE_ACCESS.update(self._old_access)

    def test_openaire_bad_expires_in_does_not_crash_token_exchange(self):
        for bad in (None, "abc", 0, -5):
            with self.subTest(expires_in=bad):
                openaire_mcp_server._OPENAIRE_ACCESS.update({"token": "", "expires_at": 0})
                with mock.patch.object(openaire_mcp_server, "OPENAIRE_REFRESH_TOKEN", "rt1"), \
                        mock.patch.object(openaire_mcp_server, "OPENAIRE_TOKEN_CACHE", ""), \
                        mock.patch.object(openaire_mcp_server, "fetch_json",
                                          return_value={"access_token": "at1",
                                                        "expires_in": bad}):
                    self.assertEqual(openaire_mcp_server._openaire_token(), "at1")
                    self.assertGreater(openaire_mcp_server._OPENAIRE_ACCESS["expires_at"],
                                       int(time.time()) + 500)

    def test_opencitations_normalizes_doi_url_and_case_prefix(self):
        cases = (
            ("https://doi.org/10.1234/ABC", "doi:10.1234%2FABC"),
            ("DOI:10.1234/ABC", "doi:10.1234%2FABC"),
            ("  doi:10.1234/abc  ", "doi:10.1234%2Fabc"),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                seen = []
                with mock.patch.object(opencitations_mcp_server, "OPENCITATIONS_TOKEN", "tok"), \
                        mock.patch.object(opencitations_mcp_server, "fetch_json",
                                          side_effect=lambda url, headers=None: seen.append(url) or []):
                    opencitations_mcp_server.opencitations_citations(raw)
                self.assertIn(expected, seen[0])
                self.assertNotIn("https%3A", seen[0])

    def test_openalex_clamps_non_positive_per_page_and_page(self):
        for bad in (0, -5, "junk"):
            with mock.patch.object(openalex_mcp_server, "API_KEY", "k"), \
                    mock.patch.object(openalex_mcp_server, "fetch_json",
                                      return_value={"meta": {"count": 0}, "results": []}) as m:
                openalex_mcp_server.search_works("x", per_page=bad, page=-2)
                url = m.call_args[0][0]
            self.assertIn("per_page=1", url)
            self.assertIn("page=1", url)


if __name__ == "__main__":
    unittest.main()
