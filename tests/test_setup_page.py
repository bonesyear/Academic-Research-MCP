"""Setup page shell: security boundaries only.

Data logic (what is configured, what is missing, where to apply) is covered at the
academic_credentials seam in tests/test_credentials.py; the page is a thin shell over it.
Run: python -m unittest tests.test_setup_page -v   (vendored CPython 3.12)
"""
import http.client
import json
import re
import socket
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

import academic_credentials as creds
import academic_http  # noqa: F401  (import SSL context setup before tests clear os.environ)
import academic_setup as setup
from academic_http import HttpError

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
        fields[creds.CONTACT_EMAIL_ENV] = "person@example.org"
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


class ImportExportPage(PageCase):
    BOUNDARY = "----AcadSetupTestBoundary42"
    PW = "482917"

    def raw_post(self, body, content_type):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("POST", "/", body=body, headers={"Content-Type": content_type})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def multipart(self, fields, files):
        chunks = []
        for name, value in fields.items():
            chunks.append(
                (f"--{self.BOUNDARY}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                 f"{value}\r\n").encode("utf-8")
            )
        for name, filename, content in files:
            chunks.append(
                (f"--{self.BOUNDARY}\r\nContent-Disposition: form-data; name=\"{name}\"; "
                 f"filename=\"{filename}\"\r\nContent-Type: application/json\r\n\r\n").encode("utf-8")
                + content + b"\r\n"
            )
        chunks.append(f"--{self.BOUNDARY}--\r\n".encode("ascii"))
        return b"".join(chunks), f"multipart/form-data; boundary={self.BOUNDARY}"

    def export(self, password=PW, confirm=PW, extra_fields=None, token=TOKEN):
        fields = {"token": token, "action": "export_credentials"}
        if password is not None:
            fields["export_password"] = password
        if confirm is not None:
            fields["export_password_confirm"] = confirm
        fields.update(extra_fields or {})
        return self.raw_post(self.form(**fields), "application/x-www-form-urlencoded")

    def import_file(self, content, password=PW, filename="creds.json", extra_files=None, fields=None):
        form_fields = {"token": TOKEN, "action": "import_credentials"}
        if password is not None:
            form_fields["import_password"] = password
        form_fields.update(fields or {})
        files = [("import_file", filename, content)]
        files.extend(extra_files or [])
        body, ctype = self.multipart(form_fields, files)
        return self.raw_post(body, ctype)

    def test_form_page_offers_encrypted_export_and_password_import_without_echo(self):
        stored_val = "stored-super-secret"
        creds.save({"CORE_API_KEY": stored_val})
        status, page = self.request("GET", self.form_url())
        self.assertEqual(status, 200)
        self.assertIn("加密导出凭据（.json）", page)
        self.assertIn('type="file" name="import_file"', page)
        self.assertIn('name="export_password"', page)
        self.assertIn('name="export_password_confirm"', page)
        self.assertIn('name="import_password"', page)
        self.assertIn('enctype="multipart/form-data"', page)
        self.assertIn("PBKDF2-SHA256", page)
        self.assertIn("AES-256-GCM", page)
        self.assertNotIn("未加密明文密钥", page)
        self.assertNotIn(stored_val, page)
        self.assertNotIn("<script", page)
        # Layout contract: credentials form first, then import/export card, then daily-prompt card.
        self.assertLess(page.index("保存并关闭</button>"), page.index("导入 / 导出凭据"))
        self.assertLess(page.index("导入 / 导出凭据"), page.index('block__title">每日自动弹页'))
        self.assertLess(page.index("Contact email<span>"), page.index("导入 / 导出凭据"))
        # Both transfer buttons share identical fixed-width styling for equal rendered lengths.
        btn_style = 'style="width:15.5rem;max-width:100%"'
        self.assertEqual(page.count(btn_style), 2)
        self.assertIn(f"<button type=\"submit\" {btn_style}>加密导出凭据（.json）</button>", page)
        self.assertIn(f"<button type=\"submit\" {btn_style}>解密并导入（.json）</button>", page)

    def test_encrypted_export_contains_no_plaintext_and_keeps_page_open(self):
        core_val, email_val, legacy_val = "core-exp-secret", "me@example.org", "not-canonical@example.org"
        creds.save({
            "CORE_API_KEY": core_val,
            "ACADEMIC_CONTACT_EMAIL": email_val,
            "UNPAYWALL_EMAIL": legacy_val,
            "SERPER_API_KEY": "",
        })
        status, headers, body = self.export()
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "application/json; charset=utf-8")
        self.assertEqual(headers.get("Content-Disposition"),
                         'attachment; filename="academic-research-credentials.json"')
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertIn("default-src 'none'", headers.get("Content-Security-Policy") or "")
        self.assertEqual(int(headers.get("Content-Length", "-1")), len(body))
        self.assertNotIn(core_val.encode(), body)
        self.assertNotIn(email_val.encode(), body)
        envelope = json.loads(body.decode("utf-8"))
        self.assertEqual(envelope["format"], creds.EXPORT_FORMAT)
        self.assertEqual(creds.decrypt_export(envelope, self.PW), {
            "CORE_API_KEY": core_val,
            "ACADEMIC_CONTACT_EMAIL": email_val,
        })
        self.assertNotIn(core_val, self.request("GET", self.form_url())[1])
        self.assertEqual(self.server.token, TOKEN)
        self.assertTrue(self.thread.is_alive())
        # A subsequent normal save still burns the token and closes the server.
        self.assertEqual(
            self.request("POST", "/", self.form(token=TOKEN, CORE_API_KEY="next"))[0], 200)
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())

    def test_export_rejects_bad_password_mismatch_missing_and_extra_fields(self):
        val = "keep-core"
        creds.save({"CORE_API_KEY": val})
        self.assertEqual(self.export(token="wrong")[0], 403)
        self.assertEqual(self.export(password="123456", confirm="123457")[0], 400)
        for bad in ("12345", "1234567", "abcdef", "１２３４５６", ""):
            self.assertEqual(self.export(password=bad, confirm=bad)[0], 400, repr(bad))
        self.assertEqual(self.export(password=None)[0], 400)
        self.assertEqual(self.export(confirm=None)[0], 400)
        over_val = "overwrite"
        self.assertEqual(self.export(extra_fields={"CORE_API_KEY": over_val})[0], 400)
        self.assertEqual(creds.load(), {"CORE_API_KEY": val})
        self.assertTrue(self.thread.is_alive())
        self.assertEqual(self.server.token, TOKEN)

    def test_multipart_import_with_password_merges_keeps_token_and_never_echoes(self):
        old_core, keep_serper, new_core = "old-core", "keep-serper", "new-core"
        tav_val = "imported-tavily-secret-9f8e7d"
        creds.save({"CORE_API_KEY": old_core, "SERPER_API_KEY": keep_serper})
        # Produce an encrypted export from a donor store, then restore target store.
        creds.save({"TAVILY_API_KEY": tav_val, "CORE_API_KEY": new_core})
        content = self.export()[2]
        creds.save({"CORE_API_KEY": old_core, "SERPER_API_KEY": keep_serper})
        status, headers, body = self.import_file(content, password=self.PW)
        page = body.decode("utf-8")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn("default-src 'none'", headers.get("Content-Security-Policy") or "")
        self.assertIn("处理 2 个非空字段", page)
        self.assertNotIn(tav_val, page)
        self.assertNotIn(new_core, page)
        self.assertNotIn(self.PW, page)
        self.assertEqual(creds.load(), {
            "CORE_API_KEY": new_core,
            "SERPER_API_KEY": keep_serper,
            "TAVILY_API_KEY": tav_val,
        })
        self.assertEqual(self.server.token, TOKEN)
        self.assertTrue(self.thread.is_alive())
        self.assertEqual(self.request("GET", self.form_url())[0], 200)

    def test_wrong_password_tamper_and_plaintext_import_rejected_without_writing(self):
        orig_val = "target-original"
        creds.save({"CORE_API_KEY": orig_val})
        target_before = creds.load()
        donor_val = "donor-secret-core-value"
        creds.save({"CORE_API_KEY": donor_val})
        content = self.export()[2]
        creds.save(target_before)

        status, _, body = self.import_file(content, password="719203")
        page = body.decode("utf-8")
        self.assertEqual(status, 400)
        self.assertIn("密码不正确", page)
        self.assertNotIn("719203", page)
        self.assertNotIn(donor_val, page)
        self.assertEqual(creds.load(), target_before)

        # Plaintext legacy JSON / unencrypted store file is no longer accepted.
        plain = json.dumps({"CORE_API_KEY": donor_val}).encode("utf-8")
        self.assertEqual(self.import_file(plain, password=self.PW)[0], 400)
        # Tampered ciphertext byte rejected by GCM tag
        env = json.loads(content.decode("utf-8"))
        import base64
        ct = bytearray(base64.b64decode(env["ciphertext"]))
        ct[-1] ^= 1
        env["ciphertext"] = base64.b64encode(bytes(ct)).decode("ascii")
        self.assertEqual(self.import_file(json.dumps(env).encode(), password=self.PW)[0], 400)
        # Invalid import password format also 400
        for bad_pw in ("12345", "1234567", "abcdef", "１２３４５６", None):
            self.assertEqual(self.import_file(content, password=bad_pw)[0], 400)
        self.assertEqual(creds.load(), target_before)
        self.assertTrue(self.thread.is_alive())
        self.assertEqual(self.server.token, TOKEN)
        # Correct password still works after failed attempts.
        self.assertEqual(self.import_file(content, password=self.PW)[0], 200)
        self.assertEqual(creds.load(), {"CORE_API_KEY": donor_val})

    def test_export_file_round_trips_through_multipart_import(self):
        payload = {name: f"k-{i}" for i, name in enumerate(creds.writable_names())}
        payload[creds.CONTACT_EMAIL_ENV] = "a@example.org"
        creds.save(payload)
        exported_body = self.export()[2]
        creds.save({})
        status, _, body = self.import_file(
            exported_body, password=self.PW, filename="academic-research-credentials.json")
        self.assertEqual(status, 200)
        self.assertEqual(creds.load(), payload)
        self.assertEqual(self.server.token, TOKEN)
        self.assertTrue(self.thread.is_alive())

    def test_import_rejects_bad_json_empty_file_and_extra_or_missing_fields(self):
        val = "unchanged"
        creds.save({"CORE_API_KEY": val})
        self.assertEqual(self.import_file(b"{not valid json")[0], 400)
        self.assertEqual(self.import_file(b"   ")[0], 400)
        status, _, body = self.import_file(b"")
        self.assertEqual(status, 400)
        self.assertIn("文件为空", body.decode("utf-8"))
        # No file part at all
        body_bytes, ctype = self.multipart(
            {"token": TOKEN, "action": "import_credentials", "import_password": self.PW}, [])
        self.assertEqual(self.raw_post(body_bytes, ctype)[0], 400)
        # Extra unexpected form field alongside action/token/password
        self.assertEqual(self.import_file(
            b'{"CORE_API_KEY":"x"}', fields={"extra": "1"})[0], 400)
        # Duplicate file part
        self.assertEqual(self.import_file(
            b'{"CORE_API_KEY":"x"}',
            extra_files=[("import_file", "second.json", b'{"CORE_API_KEY":"y"}')])[0], 400)
        # Uploading a file to export action must not export or write anything
        body_bytes, ctype = self.multipart(
            {"token": TOKEN, "action": "export_credentials",
             "export_password": self.PW, "export_password_confirm": self.PW},
            [("import_file", "x.json", b'{"CORE_API_KEY":"evil"}')])
        self.assertEqual(self.raw_post(body_bytes, ctype)[0], 400)
        self.assertEqual(creds.load(), {"CORE_API_KEY": val})
        self.assertTrue(self.thread.is_alive())
        self.assertEqual(self.server.token, TOKEN)

    def test_import_validation_failure_never_echoes_value_or_unknown_key(self):
        donor_val = "donor-key-1"
        creds.save({"CORE_API_KEY": donor_val})
        # Build a valid-GCM envelope whose decrypted inner dict is invalid on apply_import.
        pw = self.PW
        salt, nonce = b"s" * 16, b"n" * 12
        import base64
        import hashlib
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key = hashlib.pbkdf2_hmac("sha256", pw.encode("ascii"), salt, creds.KDF_ITERATIONS, dklen=32)
        tavily_val = "super-secret-value-that-must-not-leak"
        inner = json.dumps({"EVIL_UNKNOWN_FIELD": "x", "TAVILY_API_KEY": tavily_val}).encode()
        ct = AESGCM(key).encrypt(nonce, inner, creds._AAD)
        envelope = {
            "format": creds.EXPORT_FORMAT, "version": 1, "kdf": "PBKDF2-HMAC-SHA256",
            "iterations": creds.KDF_ITERATIONS,
            "salt": base64.b64encode(salt).decode(),
            "cipher": "AES-256-GCM",
            "nonce": base64.b64encode(nonce).decode(),
            "ciphertext": base64.b64encode(ct).decode(),
        }
        content = json.dumps(envelope).encode()
        status, _, body = self.import_file(content, password=pw)
        page = body.decode("utf-8")
        self.assertEqual(status, 400)
        self.assertNotIn(tavily_val, page)
        self.assertNotIn("EVIL_UNKNOWN_FIELD", page)
        self.assertEqual(creds.load(), {"CORE_API_KEY": donor_val})

    def test_multipart_import_requires_token_and_malformed_mime_is_clean_400(self):
        content = b'{"CORE_API_KEY":"nope"}'
        body_bytes, ctype = self.multipart(
            {"token": "wrong", "action": "import_credentials", "import_password": self.PW},
            [("import_file", "a.json", content)])
        self.assertEqual(self.raw_post(body_bytes, ctype)[0], 403)
        self.assertEqual(creds.load(), {})
        bad_body, bad_ctype = self.multipart(
            {"token": TOKEN, "action": "import_credentials", "import_password": self.PW},
            [("import_file", "a.json", content)])
        status, _, _ = self.raw_post(bad_body[:20], bad_ctype)
        self.assertIn(status, (400, 403))
        self.assertEqual(creds.load(), {})
        self.assertEqual(self.request("GET", self.form_url())[0], 200)

    def test_failed_store_write_on_import_returns_500_keeps_token_and_retry_works(self):
        cache = creds.STORE_DIR / "openaire_token_cache.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text('{"refresh_token": "rotated"}', encoding="utf-8")
        new_rt = "brand-new-rt"
        creds.save({"OPENAIRE_REFRESH_TOKEN": new_rt})
        payload = self.export()[2]
        creds.save({})
        cache.write_text('{"refresh_token": "rotated"}', encoding="utf-8")
        with mock.patch.object(creds, "save", side_effect=OSError("disk full")):
            status, _, body = self.import_file(payload)
        page = body.decode("utf-8")
        self.assertEqual(status, 500)
        self.assertNotIn("disk full", page)
        self.assertNotIn(new_rt, page)
        self.assertTrue(cache.exists())
        self.assertEqual(creds.load(), {})
        self.assertEqual(self.server.token, TOKEN)
        self.assertTrue(self.thread.is_alive())
        # Token survived: retrying after disk recovers succeeds.
        self.assertEqual(self.import_file(payload)[0], 200)
        self.assertEqual(creds.load()["OPENAIRE_REFRESH_TOKEN"], new_rt)
        self.assertFalse(cache.exists())


class CheckCredentialsPage(PageCase):
    def post_check(self, fields=None, token=TOKEN):
        data = {"token": token, "action": "check_credentials"}
        data.update(fields or {})
        return self.request("POST", "/", self.form(**data))

    def test_form_offers_check_button_without_script_or_echo(self):
        stored_val = "stored-core-do-not-show"
        creds.save({"CORE_API_KEY": stored_val})
        status, page = self.request("GET", self.form_url())
        self.assertEqual(status, 200)
        self.assertIn('name="action" value="check_credentials"', page)
        self.assertIn("检查凭据（在线验证）", page)
        self.assertIn("保存并关闭</button>", page)
        self.assertNotIn(stored_val, page)
        self.assertNotIn("<script", page)
        # Results appear only after a check, above the credential form.
        self.assertNotIn('id="check-results"', page)

    def test_check_report_uses_distinct_report_markup_not_form_cards(self):
        report = {
            "counts": {k: 0 for k in (
                "invalid", "missing_required", "format_error", "unverified",
                "ok", "stored_only", "missing_optional", "no_cred")},
            "rows": [{
                "backend": b, "label": "CORE" if b == "core" else "arXiv",
                "state": "ok", "tone": "ok", "status_text": "验证通过",
                "detail": "在线验证通过", "apply_url": "https://core.ac.uk/",
            } for b in ("core", "arxiv")],
            "used_overrides": False,
        }
        page = setup._form_page(TOKEN, check_report=report)
        check_html = page[page.index('id="check-results"'):page.index('class="cred-form"')]
        self.assertIn('class="report"', check_html)
        self.assertIn('class="rtable"', check_html)
        self.assertIn("只读结果 · 未写入存储", check_html)
        self.assertNotIn('class="card', check_html)
        self.assertNotIn('class="row ', check_html)
        self.assertNotIn('badge--', check_html)
        self.assertEqual(check_html.count("<tr><td"), 2)

    def test_check_uses_unsaved_form_values_without_saving_echo_or_burning_token(self):

        stored_core, typed_core, serper_val = (
            "stored-core-value-1", "typed-core-value-2", "stored-serper-value-1")
        creds.save({"CORE_API_KEY": stored_core, "SERPER_API_KEY": serper_val})
        seen = []

        def fake_probe(backend, value, timeout):
            seen.append((backend, value))
            if backend == "core":
                if value == typed_core:
                    return b"{}"
                raise HttpError("should not check stored core when overridden", status=401)
            raise HttpError("HTTP 401: unauthorized", status=401)

        with mock.patch.object(creds, "_live_probe", side_effect=fake_probe):
            status, page = self.post_check({"CORE_API_KEY": f"  {typed_core}  "})
        self.assertEqual(status, 200)
        self.assertIn('id="check-results"', page)
        check_html = page[page.index('id="check-results"'):page.index('class="cred-form"')]
        self.assertIn("CORE", check_html)
        self.assertIn("验证通过", check_html)
        self.assertIn("Serper", check_html)
        self.assertIn("无效（源站拒绝）", check_html)
        self.assertIn("表单里新填写但未保存的值", check_html)
        # Neither old nor new secret appears anywhere in the response HTML.
        self.assertNotIn(stored_core, page)
        self.assertNotIn(typed_core, page)
        self.assertNotIn(serper_val, page)
        # Store on disk was not overwritten by the check; token stays alive.
        self.assertEqual(creds.load(), {"CORE_API_KEY": stored_core, "SERPER_API_KEY": serper_val})
        self.assertEqual(self.server.token, TOKEN)
        self.assertTrue(self.thread.is_alive())
        core_seen = [val for backend, val in seen if backend == "core"]
        self.assertEqual(core_seen, [typed_core])

    def test_check_orders_invalid_missing_unverified_before_optional_and_ok(self):

        core_val, oa_val, s2_val = "core-bad-401", "oa-timeout-val", "s2-good-val"
        creds.save({"CORE_API_KEY": core_val, "OPENALEX_API_KEY": oa_val,
                    "SEMANTIC_SCHOLAR_API_KEY": s2_val})

        def fake_probe(backend, value, timeout):
            if backend == "core":
                raise HttpError("HTTP 401", status=401)
            if backend == "openalex":
                raise HttpError("connection timed out", status=None)
            return b"{}"

        with mock.patch.object(creds, "_live_probe", side_effect=fake_probe):
            status, page = self.post_check()
        self.assertEqual(status, 200)
        block = page[page.index('id="check-results"'):page.index('class="cred-form"')]
        pos_core = block.index('<td class="src">CORE</td>')
        pos_missing = block.index("缺失（必需）")
        pos_oa = block.index('<td class="src">OpenAlex</td>')
        pos_s2 = block.index('<td class="src">Semantic Scholar</td>')
        pos_arxiv = block.index('<td class="src">arXiv</td>')
        self.assertLess(pos_core, pos_missing)
        self.assertLess(pos_missing, pos_oa)
        self.assertLess(pos_oa, pos_s2)
        self.assertLess(pos_s2, pos_arxiv)
        self.assertIn("暂时无法确认", block)
        self.assertNotIn(core_val, page)
        self.assertNotIn(oa_val, page)
        self.assertNotIn(s2_val, page)
        self.assertIn("基于已保存的凭据", block)

    def test_check_never_exchanges_openaire_or_touches_token_cache(self):

        rt_val, core_val, rot_val = (
            "openaire-refresh-store-value", "core-also-present-1", "rotated-cache-value")
        creds.save({"OPENAIRE_REFRESH_TOKEN": rt_val, "CORE_API_KEY": core_val})
        cache = creds.STORE_DIR / "openaire_token_cache.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"refresh_token": rot_val}), encoding="utf-8")
        before = cache.read_bytes()
        with mock.patch.object(creds, "_live_probe", side_effect=HttpError("x", status=401)) as probe:
            status, page = self.post_check()
        self.assertEqual(status, 200)
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(probe.call_args[0][0], "core")
        self.assertIn("已填写（未在线验证）", page)
        self.assertNotIn(rt_val, page)
        self.assertEqual(cache.read_bytes(), before)

    def test_check_rejects_wrong_token_unknown_duplicate_and_multipart_fields(self):
        boundary = "----CheckCredsBoundary99"
        mp_body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"token\"\r\n\r\n{TOKEN}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"action\"\r\n\r\ncheck_credentials\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"import_file\"; filename=\"x.json\"\r\n"
            "Content-Type: application/json\r\n\r\n{}\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        conn_headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        with mock.patch.object(creds, "_live_probe") as probe:
            self.assertEqual(self.post_check(token="wrong")[0], 403)
            self.assertEqual(self.post_check({"EVIL_FIELD": "x"})[0], 400)
            body = self.form(token=TOKEN, action="check_credentials") + "&CORE_API_KEY=a&CORE_API_KEY=b"
            self.assertEqual(self.request("POST", "/", body)[0], 400)
            dup_action = self.form(token=TOKEN, action="check_credentials") + "&action=check_credentials"
            self.assertEqual(self.request("POST", "/", dup_action)[0], 400)
            import http.client
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            try:
                conn.request("POST", "/", body=mp_body, headers=conn_headers)
                self.assertEqual(conn.getresponse().status, 400)
            finally:
                conn.close()
            probe.assert_not_called()
        self.assertEqual(creds.load(), {})
        self.assertEqual(self.server.token, TOKEN)
        self.assertTrue(self.thread.is_alive())


class BilingualPage(PageCase):
    BOUNDARY = "----AcadSetupBilingualBoundary"

    def raw_post(self, body, content_type):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("POST", "/", body=body, headers={"Content-Type": content_type})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def multipart(self, fields, files):
        chunks = []
        for name, value in fields.items():
            chunks.append(
                (f"--{self.BOUNDARY}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                 f"{value}\r\n").encode("utf-8")
            )
        for name, filename, content in files:
            chunks.append(
                (f"--{self.BOUNDARY}\r\nContent-Disposition: form-data; name=\"{name}\"; "
                 f"filename=\"{filename}\"\r\nContent-Type: application/json\r\n\r\n").encode("utf-8")
                + content + b"\r\n"
            )
        chunks.append(f"--{self.BOUNDARY}--\r\n".encode("ascii"))
        return b"".join(chunks), f"multipart/form-data; boundary={self.BOUNDARY}"

    def test_default_and_invalid_lang_stay_chinese(self):
        for query in ("", "&lang=zh", "&lang=fr", "&lang=en&lang=zh"):
            status, page = self.request("GET", self.form_url() + query)
            self.assertEqual(status, 200)
            self.assertIn('<html lang="zh-CN">', page)
            self.assertIn("<h1>凭据设置</h1>", page)
            self.assertIn("保存并关闭</button>", page)

    def test_intro_english_svg_and_links_keep_csp_and_no_script(self):
        status, page, headers = self._get_with_headers(f"/?token={TOKEN}&lang=en")
        self.assertEqual(status, 200)
        self.assertIn('<html lang="en">', page)
        self.assertIn("13 scholarly and web sources behind one planning entry point", page)
        self.assertIn("Why use it for unified search", page)
        self.assertIn("MCP Host / Agent", page)
        self.assertIn("Upstream APIs", page)
        self.assertIn("DATA PLANE · RETRIEVAL PATH", page)
        self.assertNotIn("把 13 个学术与检索数据源", page)
        self.assertIn(f'href="/?token={TOKEN}&amp;step=form&amp;lang=en"', page)
        self.assertIn(f'href="/?token={TOKEN}" hreflang="zh-CN"', page)
        self.assertNotIn("<script", page)
        self.assertNotIn("<form", page)
        csp = headers.get("Content-Security-Policy") or ""
        self.assertIn("default-src 'none'", csp)
        self.assertNotIn("script-src", csp)
        self.assertNotIn("unsafe-inline; script", csp)

    def _get_with_headers(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            return response.status, response.read().decode("utf-8"), dict(response.getheaders())
        finally:
            conn.close()

    def test_form_english_sections_hidden_lang_and_back_links(self):
        secret = "stored-bilingual-secret-xyz"
        creds.save({"CORE_API_KEY": secret})
        status, page = self.request("GET", self.form_url() + "&lang=en")
        self.assertEqual(status, 200)
        self.assertIn('<html lang="en">', page)
        self.assertIn("<h1>Credential Setup</h1>", page)
        self.assertIn("Save &amp; close</button>", page)
        self.assertIn("Check credentials (online)</button>", page)
        self.assertNotIn("导入 / 导出凭据", page)
        self.assertNotIn(secret, page)
        self.assertNotIn("<script", page)
        self.assertIn("Import / Export Credentials", page)
        self.assertIn("Daily auto-prompt", page)
        self.assertIn("Required credentials", page)
        self.assertIn("Optional credentials", page)
        self.assertIn("No credential needed", page)
        self.assertIn("PubMed optional key", page)
        self.assertIn(">Configured</span>", page)
        self.assertEqual(page.count('<input type="hidden" name="lang" value="en">'), 4)
        self.assertIn(f'href="/?token={TOKEN}&amp;step=form" hreflang="zh-CN"', page)
        self.assertIn(f'href="/?token={TOKEN}&amp;lang=en"', page)
        self.assertIn(f'href="/?token={TOKEN}&amp;lang=en">← Back to gateway guide', page)

    def test_switch_links_navigate_between_intro_and_form_without_burning_token(self):
        _, form_en = self.request("GET", self.form_url() + "&lang=en")
        self.assertIn("Credential Setup", form_en)
        status, intro_zh = self.request("GET", f"/?token={TOKEN}")
        self.assertEqual(status, 200)
        self.assertIn("认识这个网关", intro_zh)
        self.assertIn(f'href="/?token={TOKEN}&amp;lang=en"', intro_zh)
        _, intro_en = self.request("GET", f"/?token={TOKEN}&lang=en")
        self.assertIn(f'href="/?token={TOKEN}&amp;step=form&amp;lang=en"', intro_en)
        self.assertEqual(self.server.token, TOKEN)

    def test_post_save_in_english_writes_store_and_done_page(self):
        status, page = self.request(
            "POST", "/", self.form(token=TOKEN, lang="en", CORE_API_KEY="saved-en-secret"))
        self.assertEqual(status, 200)
        self.assertIn('<html lang="en">', page)
        self.assertIn("<h1>Saved</h1>", page)
        self.assertIn("restart the MCP connector", page)
        self.assertIn("CORE: Configured", page)
        self.assertNotIn("saved-en-secret", page)
        self.assertNotIn("<script", page)
        self.assertEqual(creds.load()["CORE_API_KEY"], "saved-en-secret")
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())

    def test_prompt_switch_in_english_preserves_language(self):
        status, page = self.request(
            "POST", "/", self.form(token=TOKEN, lang="en", action="prompt_off"))
        self.assertEqual(status, 200)
        self.assertIn("Daily auto-prompt is off", page)
        self.assertIn("Turn daily prompt back on</button>", page)
        self.assertEqual(self.server.token, TOKEN)
        status, page = self.request(
            "POST", "/", self.form(token=TOKEN, lang="en", action="prompt_on"))
        self.assertEqual(status, 200)
        self.assertIn("Daily auto-prompt is back on.", page)
        self.assertIn("Stop auto-popping</button>", page)

    def test_export_import_and_errors_in_english(self):
        pw = "472819"
        creds.save({"CORE_API_KEY": "exp-core-secret-en"})
        status, headers, body = self.raw_post(
            self.form(token=TOKEN, lang="en", action="export_credentials",
                      export_password=pw, export_password_confirm=pw),
            "application/x-www-form-urlencoded")
        self.assertEqual(status, 200)
        self.assertEqual(creds.decrypt_export(json.loads(body.decode("utf-8")), pw),
                         {"CORE_API_KEY": "exp-core-secret-en"})

        status, _, body = self.raw_post(
            self.form(token=TOKEN, lang="en", action="export_credentials",
                      export_password=pw, export_password_confirm="472810"),
            "application/x-www-form-urlencoded")
        self.assertEqual(status, 400)
        self.assertIn(b"do not match", body)
        self.assertEqual(self.server.token, TOKEN)
        # Duplicate lang values are rejected like any duplicated strict field.
        dup = self.form(token=TOKEN, action="export_credentials", export_password=pw,
                        export_password_confirm=pw) + "&lang=en&lang=zh"
        self.assertEqual(self.request("POST", "/", dup)[0], 400)

    def test_import_multipart_in_english_merges_and_rejects_cleanly(self):
        pw = "472819"
        creds.save({"CORE_API_KEY": "old-core-en", "TAVILY_API_KEY": "donor-tav-en"})
        content = creds.encrypt_export(pw)
        envelope = json.dumps(content).encode("utf-8")
        creds.save({"CORE_API_KEY": "old-core-en"})

        body, ctype = self.multipart(
            {"token": TOKEN, "lang": "en", "action": "import_credentials", "import_password": pw},
            [("import_file", "c.json", envelope)])
        status, _, raw = self.raw_post(body, ctype)
        page = raw.decode("utf-8")
        self.assertEqual(status, 200)
        self.assertIn("Imported from file", page)
        self.assertIn('<html lang="en">', page)
        self.assertIn('<input type="hidden" name="lang" value="en">', page)
        self.assertNotIn("donor-tav-en", page)
        self.assertNotIn(pw, page)
        self.assertEqual(creds.load()["TAVILY_API_KEY"], "donor-tav-en")
        self.assertEqual(creds.load()["CORE_API_KEY"], "old-core-en")
        self.assertEqual(self.server.token, TOKEN)

        body, ctype = self.multipart(
            {"token": TOKEN, "lang": "en", "action": "import_credentials", "import_password": "999111"},
            [("import_file", "c.json", envelope)])
        status, _, raw = self.raw_post(body, ctype)
        self.assertEqual(status, 400)
        self.assertIn(b"Decryption failed", raw)
        self.assertNotIn(b"999111", raw)
        self.assertEqual(creds.load()["TAVILY_API_KEY"], "donor-tav-en")

    def test_online_check_report_english_and_all_details_translated(self):
        core_val, serper_val, oa_val = (
            "typed-core-en-secret", "bad-serper-en-secret", "limited-oa-en-secret")
        creds.save({"CORE_API_KEY": "stored-core-en"})

        def fake_probe(backend, value, timeout):
            if backend == "core":
                return b"{}"
            if backend == "serper":
                raise HttpError("HTTP 401", status=401)
            raise HttpError("HTTP 429", status=429)

        with mock.patch.object(creds, "_live_probe", side_effect=fake_probe):
            status, page = self.request(
                "POST", "/", self.form(
                    token=TOKEN, lang="en", action="check_credentials",
                    CORE_API_KEY=core_val, SERPER_API_KEY=serper_val, OPENALEX_API_KEY=oa_val))
        self.assertEqual(status, 200)
        self.assertIn('id="check-results"', page)
        block = page[page.index('id="check-results"'):page.index('class="cred-form"')]
        self.assertIn("Online Credential Check Report", block)
        self.assertIn(">Verified</span>", block)
        self.assertIn("Invalid (rejected by source)", block)
        self.assertIn("Unverified for now", block)
        self.assertIn("Source returned HTTP 401; the credential was rejected or lacks permission.", block)
        self.assertIn("Source is rate-limiting or temporarily unavailable (HTTP 429)", block)
        self.assertIn('name="lang" value="en"', page)
        self.assertNotIn("验证通过", block)
        self.assertNotIn("无效（源站拒绝）", block)
        for secret in (core_val, serper_val, oa_val):
            self.assertNotIn(secret, page)
        self.assertEqual(creds.load()["CORE_API_KEY"], "stored-core-en")
        self.assertEqual(self.server.token, TOKEN)

    def test_every_check_detail_branch_has_an_english_translation(self):
        cjk = re.compile(r"[一-鿿]")
        rows = []

        def make_prober(outcome):
            def _probe(backend, value, timeout):
                if outcome is None:
                    return b"{}"
                code, msg = outcome
                if code == "raise":
                    raise RuntimeError(msg)
                raise HttpError(msg, status=None if code == "timeout" else code)
            return _probe

        cases = [
            ("core", "k", None), ("openalex", "k", (401, "HTTP 401")),
            ("tavily", "k", (401, "HTTP 401")),
            ("core", "k", (401, "attention required cloudflare")),
            ("core", "k", (401, "not enough credits")),
            ("unpaywall", "e@example.org", (401, "HTTP 401")),
            ("pubmed", "k", (400, "api key invalid")),
            ("tavily", "k", (400, "api_key invalid")),
            ("openalex", "k", ("timeout", "timed out")),
            ("openalex", "k", (429, "HTTP 429")), ("openalex", "k", (503, "HTTP 503")),
            ("openalex", "k", (418, "HTTP 418")), ("core", "k", ("raise", "boom")),
            ("opencitations", "k", None), ("unpaywall", "e@example.org", None),
        ]
        for backend, val, outcome in cases:
            info = creds.source_info(backend)
            merged = {info["env"][0]: val} if info["env"] else {}
            merged[creds.CONTACT_EMAIL_ENV] = "e@example.org"
            rows.append(creds._check_source(info, merged, 1.0, make_prober(outcome)))

        def no_probe(backend, value, timeout):
            raise AssertionError("probe must not run on this branch")

        for name in ("crossref", "arxiv", "serper", "tavily", "pubmed", "openalex", "openaire"):
            rows.append(creds._check_source(creds.source_info(name), {}, 1.0, no_probe))
        rows.append(creds._check_source(
            creds.source_info("core"), {"CORE_API_KEY": "bad key"}, 1.0, no_probe))
        rows.append(creds._check_source(
            creds.source_info("core"), {"CORE_API_KEY": "x\ny"}, 1.0, no_probe))
        rows.append(creds._check_source(
            creds.source_info("unpaywall"), {creds.CONTACT_EMAIL_ENV: "not-an-email"}, 1.0, no_probe))
        rows.append({
            "status_text": "暂时无法确认",
            "detail": "检查超时或未能完成，不能据此判定凭据无效；请稍后重试。",
        })

        self.assertGreater(len(rows), 25)
        for row in rows:
            status_en = setup._check_status_text_en(row) if "state" in row else setup._t(
                "en", row["status_text"], "Unverified for now")
            detail_en = setup._check_detail_en(row["detail"])
            self.assertFalse(cjk.search(status_en), status_en)
            self.assertFalse(cjk.search(detail_en), detail_en)


if __name__ == "__main__":
    unittest.main()
