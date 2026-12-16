"""Setup page shell: security boundaries only.

Data logic (what is configured, what is missing, where to apply) is covered at the
academic_credentials seam in tests/test_credentials.py; the page is a thin shell over it.
Run: python -m unittest tests.test_setup_page -v   (vendored CPython 3.12)
"""
import http.client
import socket
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

import academic_credentials as creds
import academic_setup as setup

TOKEN = "tok-123"


class PageCase(unittest.TestCase):
    """Isolated store + empty environment + a live page on an ephemeral loopback port."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / ".academic-research"
        patcher = mock.patch.multiple(creds, STORE_DIR=root, STORE_PATH=root / "credentials.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict("os.environ", {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.server = setup.SetupServer(0, token=TOKEN)
        self.addCleanup(self.server.server_close)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None, content_length=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            headers = {"Content-Type": "application/x-www-form-urlencoded"} if body else {}
            if content_length is not None:
                conn.putrequest(method, path)
                conn.putheader("Content-Length", str(content_length))
                conn.endheaders()
            else:
                conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            return response.status, response.read().decode("utf-8")
        finally:
            conn.close()

    def form(self, **fields):
        return urllib.parse.urlencode(fields)


class BindAndToken(PageCase):
    def test_binds_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_get_requires_the_token(self):
        self.assertEqual(self.request("GET", "/")[0], 403)
        self.assertEqual(self.request("GET", "/?token=wrong")[0], 403)
        self.assertEqual(self.request("GET", f"/?token={TOKEN}")[0], 200)

    def test_post_requires_the_token(self):
        self.assertEqual(self.request("POST", "/", self.form(CORE_API_KEY="v"))[0], 403)
        self.assertEqual(
            self.request("POST", "/", self.form(token="wrong", CORE_API_KEY="v"))[0], 403
        )
        self.assertEqual(creds.load(), {})

    def test_token_is_one_time(self):
        body = self.form(token=TOKEN, CORE_API_KEY="v")
        self.assertEqual(self.request("POST", "/", body)[0], 200)
        # The page closes on a successful save, so a second submission has no server to
        # answer it; the cleared token is what makes it unauthenticated either way.
        self.assertEqual(self.server.token, "")
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())

    def test_oversized_body_is_refused_before_reading(self):
        status, _ = self.request("POST", "/", content_length=setup.MAX_BODY + 1)
        self.assertEqual(status, 413)
        self.assertEqual(creds.load(), {})


class NoEcho(PageCase):
    def test_form_page_never_shows_a_stored_value(self):
        creds.save({"CORE_API_KEY": "stored-secret"})
        status, page = self.request("GET", f"/?token={TOKEN}")
        self.assertEqual(status, 200)
        self.assertNotIn("stored-secret", page)
        self.assertIn("已配置", page)

    def test_saved_value_is_not_echoed_in_the_response(self):
        status, page = self.request(
            "POST", "/", self.form(token=TOKEN, CORE_API_KEY="fresh-secret")
        )
        self.assertEqual(status, 200)
        self.assertNotIn("fresh-secret", page)
        self.assertEqual(creds.load(), {"CORE_API_KEY": "fresh-secret"})

    def test_empty_field_keeps_the_existing_value(self):
        creds.save({"CORE_API_KEY": "keep-me"})
        status, _ = self.request("POST", "/", self.form(token=TOKEN, CORE_API_KEY=""))
        self.assertEqual(status, 200)
        self.assertEqual(creds.load(), {"CORE_API_KEY": "keep-me"})

    def test_unknown_field_is_rejected_and_nothing_is_written(self):
        status, _ = self.request(
            "POST", "/", self.form(token=TOKEN, EVIL_TOKEN="x", CORE_API_KEY="v")
        )
        self.assertEqual(status, 400)
        self.assertEqual(creds.load(), {})


class Lifecycle(PageCase):
    def test_server_stops_after_a_successful_save(self):
        self.assertEqual(
            self.request("POST", "/", self.form(token=TOKEN, CORE_API_KEY="v"))[0], 200
        )
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())

    def test_occupied_port_fails_loudly(self):
        holder = socket.socket()
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        self.addCleanup(holder.close)
        port = holder.getsockname()[1]
        with self.assertRaises(setup.SetupError) as caught:
            setup.SetupServer(port)
        self.assertIn(str(port), str(caught.exception))


class PageContent(PageCase):
    def test_page_lists_every_source_with_kind_and_apply_entry(self):
        _, page = self.request("GET", f"/?token={TOKEN}")
        for name in creds.SOURCES:
            info = creds.source_info(name)
            self.assertIn(info["label"], page)
            if info["apply_url"]:
                self.assertIn(info["apply_url"], page)
        self.assertIn("无需凭据", page)
        self.assertIn("需要 contact email", page)

    def test_page_discloses_every_email_recipient(self):
        _, page = self.request("GET", f"/?token={TOKEN}")
        for host in creds.EMAIL_UA_HOSTS:
            self.assertIn(host, page)
        for host in creds.EMAIL_PARAM_HOSTS:
            self.assertIn(host, page)

    def test_page_states_the_email_benefit_and_the_restart_requirement(self):
        _, page = self.request("GET", f"/?token={TOKEN}")
        self.assertIn("Unpaywall", page)
        self.assertIn("polite pool", page)
        self.assertIn("NCBI API key", page)
        self.assertIn("重启 MCP 连接器", page)

    def test_page_offers_the_non_browser_path(self):
        _, page = self.request("GET", f"/?token={TOKEN}")
        self.assertIn(str(creds.STORE_PATH), page)


if __name__ == "__main__":
    unittest.main()
