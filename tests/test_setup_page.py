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

    def form_url(self):
        return f"/?token={TOKEN}&step=form"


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
        status, page = self.request("GET", self.form_url())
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


class OpenAIRECacheInvalidation(PageCase):
    def setUp(self):
        super().setUp()
        self.cache = creds.STORE_DIR / "openaire_token_cache.json"

    def _write_cache(self):
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache.write_text('{"refresh_token": "rotated-old"}', encoding="utf-8")

    def test_changed_openaire_token_clears_cache_after_save_and_keeps_other_fields(self):
        creds.save({"OPENAIRE_REFRESH_TOKEN": "old-store-rt", "CORE_API_KEY": "keep-key"})
        self._write_cache()
        status, _ = self.request(
            "POST", "/", self.form(token=TOKEN, OPENAIRE_REFRESH_TOKEN="new-store-rt"))
        self.assertEqual(status, 200)
        self.assertFalse(self.cache.exists())
        stored = creds.load()
        self.assertEqual(stored["OPENAIRE_REFRESH_TOKEN"], "new-store-rt")
        self.assertEqual(stored["CORE_API_KEY"], "keep-key")

    def test_unchanged_openaire_token_keeps_rotation_cache(self):
        creds.save({"OPENAIRE_REFRESH_TOKEN": "same-rt"})
        self._write_cache()
        status, _ = self.request(
            "POST", "/", self.form(token=TOKEN, OPENAIRE_REFRESH_TOKEN="same-rt"))
        self.assertEqual(status, 200)
        self.assertTrue(self.cache.exists())
        self.assertEqual(self.cache.read_text(encoding="utf-8"), '{"refresh_token": "rotated-old"}')

    def test_empty_openaire_field_keeps_rotation_cache_and_store_token(self):
        creds.save({"OPENAIRE_REFRESH_TOKEN": "keep-rt"})
        self._write_cache()
        status, _ = self.request(
            "POST", "/", self.form(token=TOKEN, OPENAIRE_REFRESH_TOKEN="", CORE_API_KEY="k"))
        self.assertEqual(status, 200)
        self.assertTrue(self.cache.exists())
        self.assertEqual(creds.load()["OPENAIRE_REFRESH_TOKEN"], "keep-rt")

    def test_failed_store_save_keeps_rotation_cache(self):
        creds.save({"OPENAIRE_REFRESH_TOKEN": "old-store-rt"})
        self._write_cache()
        with mock.patch.object(creds, "save", side_effect=OSError("disk full")):
            status, _ = self.request(
                "POST", "/", self.form(token=TOKEN, OPENAIRE_REFRESH_TOKEN="new-store-rt"))
        self.assertEqual(status, 500)
        self.assertTrue(self.cache.exists())
        self.assertEqual(creds.load()["OPENAIRE_REFRESH_TOKEN"], "old-store-rt")

    def test_locked_cache_does_not_fail_successful_save(self):
        creds.save({"OPENAIRE_REFRESH_TOKEN": "old-store-rt"})
        self._write_cache()
        with mock.patch.object(Path, "unlink", side_effect=OSError("locked")):
            status, _ = self.request(
                "POST", "/", self.form(token=TOKEN, OPENAIRE_REFRESH_TOKEN="new-store-rt"))
        self.assertEqual(status, 200)
        self.assertTrue(self.cache.exists())
        self.assertEqual(creds.load()["OPENAIRE_REFRESH_TOKEN"], "new-store-rt")

    def test_env_override_cache_path_is_also_cleared(self):
        env_cache = self.cache.parent / "custom" / "override.json"
        env_cache.parent.mkdir(parents=True, exist_ok=True)
        env_cache.write_text('{"refresh_token": "override-rt"}', encoding="utf-8")
        self._write_cache()
        with mock.patch.dict("os.environ", {"OPENAIRE_TOKEN_CACHE": str(env_cache)}):
            creds.invalidate_openaire_token_cache()
        self.assertFalse(env_cache.exists())
        self.assertFalse(self.cache.exists())


class PageContent(PageCase):
    def test_page_lists_every_source_with_kind_and_apply_entry(self):
        _, page = self.request("GET", self.form_url())
        for name in creds.SOURCES:
            info = creds.source_info(name)
            self.assertIn(info["label"], page)
            if info["apply_url"]:
                self.assertIn(info["apply_url"], page)
        self.assertIn("无需凭据", page)
        self.assertIn("需要 contact email", page)

    def test_page_discloses_every_email_recipient(self):
        _, page = self.request("GET", self.form_url())
        for host in creds.EMAIL_UA_HOSTS:
            self.assertIn(host, page)
        for host in creds.EMAIL_PARAM_HOSTS:
            self.assertIn(host, page)

    def test_page_states_the_email_benefit_and_the_restart_requirement(self):
        _, page = self.request("GET", self.form_url())
        self.assertIn("Unpaywall", page)
        self.assertIn("polite pool", page)
        self.assertIn("NCBI API key", page)
        self.assertIn("重启 MCP 连接器", page)

    def test_page_offers_the_non_browser_path(self):
        _, page = self.request("GET", self.form_url())
        self.assertIn(str(creds.STORE_PATH), page)

    def test_pubmed_key_sits_last_outside_opt_group_with_optional_note(self):
        _, page = self.request("GET", self.form_url())
        self.assertEqual(page.count('name="NCBI_API_KEY"'), 1)
        opt_block = page.split("可选凭据<span>", 1)[1].split("无需凭据<span>", 1)[0]
        self.assertNotIn("NCBI_API_KEY", opt_block)
        self.assertIn("OPENALEX_API_KEY", opt_block)

        idx_input = page.index('name="NCBI_API_KEY"')
        self.assertGreater(idx_input, page.index("无需凭据<span>"))
        self.assertLess(idx_input, page.index(">保存并关闭</button>"))
        self.assertGreater(idx_input, page.rindex('<input type="text"'))
        self.assertIn("放在最后 · 不填不影响检索，也不触发每日弹页", page)
        self.assertIn("此项留空不会触发每日自动弹页。", page)
        self.assertIn("仅 PubMed 未填不会弹页", page)
        pubmed_row = page[page.rindex('<div class="row ', 0, idx_input):idx_input]
        self.assertIn('row--plain', pubmed_row)
        self.assertIn('可选 key', pubmed_row)

    def test_pubmed_row_shows_configured_without_echo_when_key_saved(self):
        creds.save({"NCBI_API_KEY": "stored-pubmed-secret"})
        _, page = self.request("GET", self.form_url())
        self.assertNotIn("stored-pubmed-secret", page)
        idx_input = page.index('name="NCBI_API_KEY"')
        pubmed_row = page[page.rindex('<div class="row ', 0, idx_input):idx_input]
        self.assertIn('row--ok', pubmed_row)
        self.assertIn('已配置', pubmed_row)

    def test_saving_all_but_pubmed_leaves_key_unset_and_never_pops(self):
        fields = {name: "v" for name in creds.writable_names() if name != "NCBI_API_KEY"}
        status, _ = self.request("POST", "/", self.form(token=TOKEN, **fields))
        self.assertEqual(status, 200)
        self.assertNotIn("NCBI_API_KEY", creds.load())
        with mock.patch.object(setup.subprocess, "Popen") as popen:
            setup.maybe_prompt()
        popen.assert_not_called()
        self.assertFalse((creds.STORE_DIR / ".setup_prompted").exists())

    def test_page_copy_distinguishes_page_link_from_saved_keys(self):
        _, page = self.request("GET", self.form_url())
        self.assertIn("本次页面链接失效；刚保存的 API key 和 token 不受影响", page)
        self.assertNotIn("token 立即失效", page)
        self.assertIn("本次页面链接已失效；刚保存的凭据不受影响", setup._done_page())

        wrong = self.request("POST", "/", self.form(token="wrong", CORE_API_KEY="v"))[1]
        self.assertIn("链接访问参数缺失或不符", wrong)
        with mock.patch.object(creds, "save", side_effect=OSError("disk full")):
            failed = self.request("POST", "/", self.form(token=TOKEN, CORE_API_KEY="v"))[1]
        self.assertIn("本页仍可提交", failed)
        self.assertNotIn("本页与 token", failed)


class PromptSwitch(PageCase):
    def test_page_offers_the_switch(self):
        _, page = self.request("GET", self.form_url())
        self.assertIn("不再自动弹出", page)
        self.assertIn('name="action"', page)

    def test_turning_off_writes_only_the_marker_and_keeps_the_page_open(self):
        status, page = self.request("POST", "/", self.form(token=TOKEN, action="prompt_off"))
        self.assertEqual(status, 200)
        self.assertIn("已关闭每日自动弹页", page)
        self.assertIn("重新开启每日提醒", page)
        self.assertTrue((creds.STORE_DIR / ".setup_prompt_disabled").exists())
        self.assertEqual(creds.load(), {})
        self.assertEqual(self.server.token, TOKEN)
        self.assertTrue(self.thread.is_alive())

        with mock.patch.object(setup.subprocess, "Popen") as popen:
            setup.maybe_prompt()
        popen.assert_not_called()

        status, page = self.request("POST", "/", self.form(token=TOKEN, action="prompt_on"))
        self.assertEqual(status, 200)
        self.assertIn("已重新开启每日自动弹页", page)
        self.assertFalse((creds.STORE_DIR / ".setup_prompt_disabled").exists())

    def test_switch_cannot_be_combined_with_credential_fields(self):
        status, _ = self.request(
            "POST", "/", self.form(token=TOKEN, action="prompt_off", CORE_API_KEY="v"))
        self.assertEqual(status, 400)
        self.assertEqual(creds.load(), {})
        self.assertFalse((creds.STORE_DIR / ".setup_prompt_disabled").exists())

    def test_switch_requires_the_token(self):
        status, _ = self.request("POST", "/", self.form(action="prompt_off"))
        self.assertEqual(status, 403)
        self.assertFalse((creds.STORE_DIR / ".setup_prompt_disabled").exists())

    def test_env_var_off_is_shown_honestly_and_never_cleared_by_the_page(self):
        with mock.patch.dict("os.environ", {setup.PROMPT_ENV: "0"}, clear=False):
            _, page = self.request("GET", self.form_url())
            self.assertIn("正在强制关闭", page)
            self.assertNotIn(">不再自动弹出<", page)
            status, _ = self.request(
                "POST", "/", self.form(token=TOKEN, action="prompt_on"))
            self.assertEqual(status, 200)
            self.assertFalse((creds.STORE_DIR / ".setup_prompt_disabled").exists())

    def test_saving_credentials_does_not_change_the_switch(self):
        status, _ = self.request("POST", "/", self.form(token=TOKEN, CORE_API_KEY="v"))
        self.assertEqual(status, 200)
        self.assertFalse((creds.STORE_DIR / ".setup_prompt_disabled").exists())


class Hardening(PageCase):
    def test_non_ascii_token_is_a_clean_403_and_server_keeps_running(self):
        self.assertEqual(self.request("GET", "/?token=%C3%A9")[0], 403)
        status, _ = self.request("POST", "/", f"token=%C3%A9&CORE_API_KEY=v")
        self.assertEqual(status, 403)
        self.assertEqual(creds.load(), {})
        self.assertTrue(self.thread.is_alive())
        self.assertEqual(self.request("GET", f"/?token={TOKEN}")[0], 200)

    def test_responses_carry_csp_and_frame_denial_headers(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", f"/?token={TOKEN}")
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 200)
            csp = response.getheader("Content-Security-Policy") or ""
            self.assertIn("default-src 'none'", csp)
            self.assertIn("form-action 'self'", csp)
            self.assertIn("frame-ancestors 'none'", csp)
            self.assertEqual(response.getheader("X-Frame-Options"), "DENY")
        finally:
            conn.close()

    def test_failed_save_returns_500_keeps_token_and_allows_retry(self):
        with mock.patch.object(creds, "save", side_effect=OSError("disk full")):
            status, page = self.request("POST", "/", self.form(token=TOKEN, CORE_API_KEY="v"))
            self.assertEqual(status, 500)
            self.assertNotIn("disk full", page)
            self.assertEqual(self.server.token, TOKEN)
            self.assertTrue(self.thread.is_alive())
        self.assertEqual(creds.load(), {})
        status, _ = self.request("POST", "/", self.form(token=TOKEN, CORE_API_KEY="v"))
        self.assertEqual(status, 200)
        self.assertEqual(creds.load(), {"CORE_API_KEY": "v"})

    def test_failed_switch_write_returns_500_keeps_token_and_marker_unchanged(self):
        with mock.patch.object(setup, "_set_prompt_disabled", side_effect=OSError("read-only")):
            status, _ = self.request("POST", "/", self.form(token=TOKEN, action="prompt_off"))
        self.assertEqual(status, 500)
        self.assertEqual(self.server.token, TOKEN)
        self.assertTrue(self.thread.is_alive())
        self.assertFalse((creds.STORE_DIR / ".setup_prompt_disabled").exists())

    def test_unauthenticated_or_invalid_requests_do_not_refresh_idle_timer(self):
        self.server.last_request = 12345.0
        self.assertEqual(self.request("GET", "/?token=wrong")[0], 403)
        self.assertEqual(self.request("POST", "/", self.form(token="wrong", CORE_API_KEY="v"))[0], 403)
        self.assertEqual(self.request("POST", "/", content_length=setup.MAX_BODY + 1)[0], 413)
        self.assertEqual(self.server.last_request, 12345.0)
        self.assertEqual(self.request("GET", f"/?token={TOKEN}")[0], 200)
        self.assertGreater(self.server.last_request, 12345.0)

    def test_stalled_body_client_does_not_block_other_clients_or_shutdown(self):
        stalled = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.addCleanup(stalled.close)
        stalled.sendall(b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                        b"Content-Length: 600\r\n\r\ntoken=abc")
        self.assertEqual(self.request("GET", f"/?token={TOKEN}")[0], 200)
        self.assertTrue(self.thread.is_alive())

    def test_invalid_ports_fail_with_setup_error(self):
        for bad in (-1, 65536, "abc", "70000", True, 1.5):
            with self.subTest(port=bad):
                with self.assertRaises(setup.SetupError):
                    setup.SetupServer(bad)


class IntroPage(PageCase):
    def test_bare_url_serves_intro_then_form_step_serves_form(self):
        status, intro = self.request("GET", f"/?token={TOKEN}")
        self.assertEqual(status, 200)
        self.assertIn("使用说明", intro)
        self.assertIn("认识这个网关", intro)
        self.assertIn("为什么用它统一检索", intro)
        self.assertIn("<svg", intro)
        self.assertIn("13 个源中有 10 个提供匿名工具", intro)
        self.assertNotIn("<form", intro)
        self.assertNotIn("<script", intro)

        status, form = self.request("GET", self.form_url())
        self.assertEqual(status, 200)
        self.assertIn("保存并关闭", form)
        self.assertIn('name="CORE_API_KEY"', form)
        self.assertNotIn("<form", intro)

    def test_cta_links_carry_token_both_ways_without_burning_it(self):
        _, intro = self.request("GET", f"/?token={TOKEN}")
        self.assertEqual(intro.count('href="/?token=' + TOKEN + '&amp;step=form"'), 2)
        self.assertEqual(self.server.token, TOKEN)

        _, form = self.request("GET", self.form_url())
        self.assertIn('href="/?token=' + TOKEN + '">← 返回网关介绍', form)
        status, back = self.request("GET", f"/?token={TOKEN}")
        self.assertEqual(status, 200)
        self.assertIn("认识这个网关", back)
        self.assertEqual(creds.load(), {})
        self.assertEqual(self.server.token, TOKEN)

    def test_intro_never_echoes_stored_secret_and_requires_token(self):
        creds.save({"CORE_API_KEY": "stored-secret"})
        status, intro = self.request("GET", f"/?token={TOKEN}")
        self.assertEqual(status, 200)
        self.assertNotIn("stored-secret", intro)
        self.assertEqual(self.request("GET", f"/?token=wrong&step=form")[0], 403)
        self.assertEqual(self.request("GET", f"/?token={TOKEN}&step=unknown")[0], 200)

    def test_intro_carries_csp_headers_and_no_external_resources(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", f"/?token={TOKEN}")
            response = conn.getresponse()
            page = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn("default-src 'none'", response.getheader("Content-Security-Policy") or "")
            self.assertEqual(response.getheader("X-Frame-Options"), "DENY")
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertNotIn('src="http', page)
            self.assertNotIn('href="http', page)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
