"""Credential seam: store round-trip, env overlay, tool-level availability.

Availability is tool-level because tavily works keyless for search and extract only;
a per-backend boolean would report tavily_crawl as usable with no credentials.
Run: python -m unittest tests.test_credentials -v   (vendored CPython 3.12)
"""
import base64
import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import academic_credentials as creds

ROUTES = {
    "tavily_search": "tavily",
    "tavily_extract": "tavily",
    "tavily_crawl": "tavily",
    "tavily_map": "tavily",
    "tavily_research_submit": "tavily",
    "tavily_research_poll": "tavily",
    "core_search": "core",
    "core_get_output": "core",
    "unpaywall_lookup": "unpaywall",
    "openalex_search_works": "openalex",
    "pubmed_search_articles": "pubmed",
    "arxiv_search_papers": "arxiv",
    "datacite_search": "datacite",
}


class StoreCase(unittest.TestCase):
    """Redirect the credential store into a temp dir so tests never touch the real one."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / ".academic-research"
        patcher = mock.patch.multiple(creds, STORE_DIR=root, STORE_PATH=root / "credentials.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        # Isolate from ambient env credentials (e.g. http_fakes' module-level test email).
        env = mock.patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)


class StoreTest(StoreCase):
    def test_missing_store_reads_as_empty(self):
        self.assertEqual(creds.load(), {})

    def test_malformed_store_reads_as_empty(self):
        creds.STORE_DIR.mkdir(parents=True)
        creds.STORE_PATH.write_text("{not json", encoding="utf-8")
        self.assertEqual(creds.load(), {})

    def test_non_object_store_reads_as_empty(self):
        creds.STORE_DIR.mkdir(parents=True)
        creds.STORE_PATH.write_text('["a"]', encoding="utf-8")
        self.assertEqual(creds.load(), {})

    def test_save_then_load_round_trips(self):
        creds.save({"CORE_API_KEY": "k"})
        self.assertEqual(creds.load(), {"CORE_API_KEY": "k"})

    def test_invalidate_openaire_token_cache_clears_default_and_env_override(self):
        default_cache = creds.STORE_DIR / "openaire_token_cache.json"
        default_cache.parent.mkdir(parents=True, exist_ok=True)
        default_cache.write_text('{"refresh_token": "r1"}', encoding="utf-8")
        override = creds.STORE_DIR / "custom" / "override.json"
        override.parent.mkdir(parents=True, exist_ok=True)
        override.write_text('{"refresh_token": "r2"}', encoding="utf-8")
        with mock.patch.dict(os.environ, {"OPENAIRE_TOKEN_CACHE": str(override)}):
            creds.invalidate_openaire_token_cache()
        self.assertFalse(default_cache.exists())
        self.assertFalse(override.exists())

    def test_invalidate_openaire_token_cache_without_files_is_noop(self):
        with mock.patch.dict(os.environ, {"OPENAIRE_TOKEN_CACHE": ""}):
            creds.invalidate_openaire_token_cache()
        self.assertFalse((creds.STORE_DIR / "openaire_token_cache.json").exists())

    def test_save_creates_directory_and_leaves_no_temp_file(self):
        creds.save({"CORE_API_KEY": "k"})
        self.assertEqual([p.name for p in creds.STORE_DIR.iterdir()], ["credentials.json"])

    def test_save_replaces_existing_store(self):
        creds.save({"CORE_API_KEY": "old"})
        creds.save({"CORE_API_KEY": "new"})
        self.assertEqual(creds.load(), {"CORE_API_KEY": "new"})

    def test_failed_replace_keeps_previous_store_and_cleans_up(self):
        creds.save({"CORE_API_KEY": "old"})
        with mock.patch("os.replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                creds.save({"CORE_API_KEY": "new"})
        self.assertEqual([p.name for p in creds.STORE_DIR.iterdir()], ["credentials.json"])
        self.assertEqual(creds.load(), {"CORE_API_KEY": "old"})


class ResolveEnvTest(StoreCase):
    def test_returns_only_stored_values_for_that_backend(self):
        creds.save({"CORE_API_KEY": "k", "SERPER_API_KEY": "s"})
        self.assertEqual(creds.resolve_env("core"), {"CORE_API_KEY": "k"})
        self.assertEqual(creds.resolve_env("serper"), {"SERPER_API_KEY": "s"})

    def test_empty_store_yields_no_overlay(self):
        self.assertEqual(creds.resolve_env("core"), {})

    def test_backend_without_credentials_yields_no_overlay(self):
        creds.save({"CORE_API_KEY": "k"})
        self.assertEqual(creds.resolve_env("datacite"), {})

    def test_unknown_backend_yields_no_overlay(self):
        self.assertEqual(creds.resolve_env("nope"), {})

    def test_blank_stored_value_is_not_forwarded(self):
        creds.save({"CORE_API_KEY": ""})
        self.assertEqual(creds.resolve_env("core"), {})


class AvailabilityTest(StoreCase):
    def test_zero_credentials_marks_tavily_per_tool(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            got = creds.availability(ROUTES)
        self.assertEqual(got["tavily_search"]["state"], "ready")
        self.assertEqual(got["tavily_extract"]["state"], "ready")
        for tool in ("tavily_crawl", "tavily_map", "tavily_research_submit", "tavily_research_poll"):
            self.assertEqual(got[tool]["state"], "unconfigured")
            self.assertEqual(got[tool]["missing"], ("TAVILY_API_KEY",))

    def test_missing_required_credential_is_unconfigured(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            got = creds.availability(ROUTES)
        self.assertEqual(got["core_search"]["state"], "unconfigured")
        self.assertEqual(got["core_get_output"]["state"], "unconfigured")
        self.assertEqual(got["core_search"]["missing"], ("CORE_API_KEY",))

    def test_missing_optional_credential_is_degraded(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            got = creds.availability(ROUTES)
        self.assertEqual(got["openalex_search_works"]["state"], "degraded")
        self.assertEqual(got["pubmed_search_articles"]["state"], "degraded")

    def test_backends_without_credentials_are_ready(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            got = creds.availability(ROUTES)
        self.assertEqual(got["arxiv_search_papers"]["state"], "ready")
        self.assertEqual(got["datacite_search"]["state"], "ready")
        self.assertEqual(got["arxiv_search_papers"]["missing"], ())

    def test_stored_credential_satisfies_requirement(self):
        creds.save({"CORE_API_KEY": "k", "TAVILY_API_KEY": "t"})
        with mock.patch.dict(os.environ, {}, clear=True):
            got = creds.availability(ROUTES)
        self.assertEqual(got["core_search"]["state"], "ready")
        self.assertEqual(got["tavily_crawl"]["state"], "ready")
        self.assertEqual(got["tavily_crawl"]["missing"], ())

    def test_environment_satisfies_requirement(self):
        with mock.patch.dict(os.environ, {"CORE_API_KEY": "k"}, clear=True):
            got = creds.availability(ROUTES)
        self.assertEqual(got["core_search"]["state"], "ready")

    def test_any_of_chain_accepts_any_email_variable(self):
        for name in ("ACADEMIC_CONTACT_EMAIL", "UNPAYWALL_EMAIL", "OPENALEX_DEFAULT_EMAIL"):
            with self.subTest(name=name):
                creds.save({name: "someone@example.com"})
                with mock.patch.dict(os.environ, {}, clear=True):
                    got = creds.availability(ROUTES)
                self.assertEqual(got["unpaywall_lookup"]["state"], "ready")
                creds.save({})

    def test_any_of_chain_reports_every_unsatisfied_name(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            got = creds.availability(ROUTES)
        self.assertEqual(
            got["unpaywall_lookup"]["missing"],
            ("ACADEMIC_CONTACT_EMAIL", "UNPAYWALL_EMAIL", "OPENALEX_DEFAULT_EMAIL"),
        )

    def test_entry_reports_owning_backend(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            got = creds.availability(ROUTES)
        self.assertEqual(got["tavily_crawl"]["backend"], "tavily")

    def test_unknown_backend_is_ready_with_nothing_missing(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            got = creds.availability({"mystery_tool": "mystery-backend"})
        self.assertEqual(got["mystery_tool"], {"backend": "mystery-backend", "state": "ready", "missing": ()})


class ImportExportTest(StoreCase):
    def test_export_keeps_only_non_empty_writable_strings(self):
        core_val, email_val, legacy_val = "core-k", "me@example.org", "legacy@example.org"
        creds.save({
            "CORE_API_KEY": f"  {core_val}  ",
            "ACADEMIC_CONTACT_EMAIL": email_val,
            "SERPER_API_KEY": "",
            "OPENALEX_API_KEY": "   ",
            "UNPAYWALL_EMAIL": legacy_val,
            "NOT_A_CREDENTIAL": "do-not-export",
        })
        self.assertEqual(creds.export_data(), {
            "CORE_API_KEY": core_val,
            "ACADEMIC_CONTACT_EMAIL": email_val,
        })

    def test_export_then_import_round_trips_into_empty_store(self):
        payload = {name: f"val-{i}" for i, name in enumerate(creds.writable_names())}
        payload[creds.CONTACT_EMAIL_ENV] = "person@example.com"
        creds.save(payload)
        exported = creds.export_data()
        creds.save({})
        applied, changed = creds.apply_import(exported)
        self.assertEqual((applied, changed), (len(exported), len(exported)))
        self.assertEqual(creds.export_data(), exported)

    def test_import_merges_non_empty_and_never_erases_unlisted_or_blank(self):
        old_core, keep_serper = "old-core", "keep-serper"
        new_core, tavily_val = "new-core", "tavily-k"
        creds.save({"CORE_API_KEY": old_core, "SERPER_API_KEY": keep_serper})
        applied, changed = creds.apply_import({
            "CORE_API_KEY": f"  {new_core}  ",
            "TAVILY_API_KEY": tavily_val,
            "OPENALEX_API_KEY": "   ",
        })
        self.assertEqual((applied, changed), (2, 2))
        self.assertEqual(creds.load(), {
            "CORE_API_KEY": new_core,
            "SERPER_API_KEY": keep_serper,
            "TAVILY_API_KEY": tavily_val,
        })

    def test_import_unchanged_values_reports_zero_changed(self):
        val = "same-core"
        creds.save({"CORE_API_KEY": val})
        self.assertEqual(creds.apply_import({"CORE_API_KEY": val}), (1, 0))

    def test_invalid_imports_reject_all_atomically_and_never_echo_secrets(self):
        original = "original-core"
        new_core = "should-not-land"
        creds.save({"CORE_API_KEY": original})
        crlf_val = "abc\r\nInjected-Header: yes"
        tab_val, nul_val, del_val = "abc\tdef", "abc\x00def", "abc\x7fdef"
        cases = [
            ("not a dict", ["CORE_API_KEY"]),
            ("unknown name", {"EVIL_UNKNOWN_KEY": "x", "CORE_API_KEY": new_core}),
            ("non string value", {"CORE_API_KEY": 12345}),
            ("crlf injection", {"CORE_API_KEY": crlf_val}),
            ("tab control char", {"TAVILY_API_KEY": tab_val}),
            ("nul control char", {"TAVILY_API_KEY": nul_val}),
            ("del control char", {"TAVILY_API_KEY": del_val}),
            ("bad email", {creds.CONTACT_EMAIL_ENV: "not-an-email"}),
            ("email with space", {creds.CONTACT_EMAIL_ENV: "a b@example.org"}),
            ("empty object", {}),
            ("all blank values", {"CORE_API_KEY": "   "}),
        ]
        for label, payload in cases:
            with self.subTest(label=label):
                with self.assertRaises(ValueError) as caught:
                    creds.apply_import(payload)
                message = str(caught.exception)
                self.assertNotIn(new_core, message)
                self.assertNotIn("EVIL_UNKNOWN_KEY", message)
                self.assertNotIn("abc", message)
                self.assertEqual(creds.load(), {"CORE_API_KEY": original})

    def test_failed_import_keeps_openaire_rotation_cache(self):
        old_rt, new_rt = "old-rt", "new-rt"
        creds.save({"OPENAIRE_REFRESH_TOKEN": old_rt})
        cache = creds.STORE_DIR / "openaire_token_cache.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text('{"refresh_token": "rotated"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            creds.apply_import({"OPENAIRE_REFRESH_TOKEN": new_rt, "BAD_FIELD": "x"})
        self.assertTrue(cache.exists())
        self.assertEqual(creds.load()["OPENAIRE_REFRESH_TOKEN"], old_rt)

    def test_import_openaire_cache_invalidation_only_on_change_after_save(self):
        same_rt, new_rt = "same-rt", "new-rt"
        creds.save({"OPENAIRE_REFRESH_TOKEN": same_rt})
        cache = creds.STORE_DIR / "openaire_token_cache.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text('{"refresh_token": "rotated"}', encoding="utf-8")
        creds.apply_import({"OPENAIRE_REFRESH_TOKEN": same_rt})
        self.assertTrue(cache.exists())
        creds.apply_import({"OPENAIRE_REFRESH_TOKEN": new_rt})
        self.assertFalse(cache.exists())

    def test_failed_store_write_on_import_keeps_store_and_cache(self):
        old_rt, new_rt = "old-rt", "new-rt"
        creds.save({"OPENAIRE_REFRESH_TOKEN": old_rt})
        cache = creds.STORE_DIR / "openaire_token_cache.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text('{"refresh_token": "rotated"}', encoding="utf-8")
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                creds.apply_import({"OPENAIRE_REFRESH_TOKEN": new_rt})
        self.assertEqual(creds.load()["OPENAIRE_REFRESH_TOKEN"], old_rt)
        self.assertTrue(cache.exists())


class EncryptionTest(StoreCase):
    def test_password_rule_exact_ascii_digits_only(self):
        self.assertTrue(creds.valid_export_password("012345"))
        self.assertTrue(creds.valid_export_password("000000"))
        for bad in ("12345", "1234567", "12345a", "abcdef", " 123456", "123456 ",
                    "１２３４５６", "١٢٣٤٥٦", "", None, 123456, ["123456"]):
            with self.subTest(bad=repr(bad)):
                self.assertFalse(creds.valid_export_password(bad))

    def test_encrypt_decrypt_round_trip_leaves_no_plaintext_in_envelope(self):
        pw = "482917"
        core_val, email_val = "core-plain-value-xyz", "person@example.org"
        creds.save({"CORE_API_KEY": core_val, "ACADEMIC_CONTACT_EMAIL": email_val})
        env = creds.encrypt_export(pw)
        self.assertEqual(set(env), {
            "format", "version", "kdf", "iterations", "salt", "cipher", "nonce", "ciphertext",
        })
        raw = json.dumps(env, ensure_ascii=False)
        self.assertNotIn(core_val, raw)
        self.assertNotIn(email_val, raw)
        self.assertNotIn(pw, raw)
        self.assertEqual(creds.decrypt_export(env, pw), {
            "CORE_API_KEY": core_val, "ACADEMIC_CONTACT_EMAIL": email_val,
        })
        # Envelope works on its own without touching the store.
        self.assertEqual(creds.load(), {
            "CORE_API_KEY": core_val, "ACADEMIC_CONTACT_EMAIL": email_val,
        })
        # Ciphertext really is non-empty bytes and longer than plaintext JSON (GCM tag).
        ct = base64.b64decode(env["ciphertext"])
        self.assertGreater(len(ct), 16)

    def test_encrypt_uses_fresh_random_salt_and_nonce_each_time(self):
        pw, val = "482917", "random-check-core"
        creds.save({"CORE_API_KEY": val})
        env1, env2 = creds.encrypt_export(pw), creds.encrypt_export(pw)
        self.assertNotEqual(env1["salt"], env2["salt"])
        self.assertNotEqual(env1["nonce"], env2["nonce"])
        self.assertNotEqual(env1["ciphertext"], env2["ciphertext"])
        self.assertEqual(creds.decrypt_export(env1, pw), creds.decrypt_export(env2, pw))

    def test_wrong_password_and_tampering_fail_closed_without_writing_store(self):
        pw, wrong_pw = "482917", "719203"
        orig_val, rot_val = "before-import-core", "cached-rotation"
        creds.save({"CORE_API_KEY": orig_val})
        cache = creds.STORE_DIR / "openaire_token_cache.json"
        cache.write_text(json.dumps({"refresh_token": rot_val}), encoding="utf-8")
        env = creds.encrypt_export(pw)
        with self.assertRaises(ValueError) as caught:
            creds.decrypt_export(env, wrong_pw)
        self.assertNotIn(pw, str(caught.exception))
        self.assertNotIn(wrong_pw, str(caught.exception))

        cases = []

        def mutated(key, value):
            clone = copy.deepcopy(env)
            clone[key] = value
            cases.append(clone)

        bad_ct = bytearray(base64.b64decode(env["ciphertext"]))
        bad_ct[0] ^= 1
        mutated("ciphertext", base64.b64encode(bytes(bad_ct)).decode("ascii"))
        bad_salt = bytearray(base64.b64decode(env["salt"]))
        bad_salt[0] ^= 1
        mutated("salt", base64.b64encode(bytes(bad_salt)).decode("ascii"))
        mutated("nonce", base64.b64encode(b"0" * 12).decode("ascii"))
        mutated("salt", base64.b64encode(b"short").decode("ascii"))
        mutated("nonce", "!!!not-base64!!!")
        mutated("format", "plain-json")
        mutated("version", 2)
        mutated("version", True)
        mutated("kdf", "md5")
        mutated("cipher", "AES-CBC")
        mutated("iterations", 10 ** 9)
        mutated("iterations", 10)
        mutated("iterations", True)
        mutated("iterations", "200000")
        cases.extend([None, [], "json", {"format": creds.EXPORT_FORMAT}])

        for i, bad_env in enumerate(cases):
            with self.subTest(case=i):
                with self.assertRaises(ValueError):
                    creds.decrypt_export(bad_env, pw)
        for bad_pw in ("12345", "1234567", "abcdef", "１２３４５６", ""):
            with self.assertRaises(ValueError):
                creds.decrypt_export(env, bad_pw)
        self.assertEqual(creds.load(), {"CORE_API_KEY": orig_val})
        self.assertTrue(cache.exists())


class CredentialCheckTest(StoreCase):
    def test_missing_categories_order_and_no_cred(self):
        calls = []

        def prober(backend, value, timeout):
            calls.append(backend)
            return b"{}"

        report = creds.check_credentials(prober=prober)
        states = {r["backend"]: r["state"] for r in report["rows"]}
        for backend in ("core", "serper", "tavily", "unpaywall"):
            self.assertEqual(states[backend], "missing_required")
        for backend in ("openalex", "semantic-scholar", "pubmed", "opencitations", "openaire"):
            self.assertEqual(states[backend], "missing_optional")
        for backend in ("arxiv", "crossref", "europepmc", "datacite"):
            self.assertEqual(states[backend], "no_cred")
        self.assertEqual(calls, [])
        order_keys = [creds._CHECK_ORDER[r["state"]] for r in report["rows"]]
        self.assertEqual(order_keys, sorted(order_keys))
        self.assertEqual(sum(report["counts"].values()), len(creds.SOURCES))

    def test_live_results_classify_invalid_and_never_conflate_timeout_with_invalid(self):
        from academic_http import HttpError

        core_val, serper_val, tav_val = "core-ok-val", "serper-bad-val", "tav-timeout-val"
        oa_val, s2_val, pm_val = "oa-rate-val", "s2-bad-val", "pm-ok-val"
        oc_val, mail_val = "oc-reach-val", "person@example.org"
        creds.save({
            "CORE_API_KEY": core_val, "SERPER_API_KEY": serper_val, "TAVILY_API_KEY": tav_val,
            "OPENALEX_API_KEY": oa_val, "SEMANTIC_SCHOLAR_API_KEY": s2_val,
            "NCBI_API_KEY": pm_val, "OPENCITATIONS_ACCESS_TOKEN": oc_val,
            "ACADEMIC_CONTACT_EMAIL": mail_val,
        })

        def prober(backend, value, timeout):
            if backend == "serper":
                raise HttpError(f"HTTP 403: rejected {value}", status=403)
            if backend == "tavily":
                raise HttpError("network timed out", status=None, retryable=True)
            if backend == "openalex":
                raise HttpError("HTTP 429: slow down", status=429, retryable=True)
            if backend == "semantic-scholar":
                raise HttpError("HTTP 403", status=403)
            return b"{}"

        report = creds.check_credentials(prober=prober)
        rows = {r["backend"]: r for r in report["rows"]}
        self.assertEqual(rows["core"]["state"], "ok")
        self.assertEqual(rows["serper"]["state"], "invalid")
        self.assertEqual(rows["tavily"]["state"], "unverified")
        self.assertEqual(rows["openalex"]["state"], "unverified")
        self.assertEqual(rows["semantic-scholar"]["state"], "invalid")
        self.assertEqual(rows["pubmed"]["state"], "ok")
        self.assertEqual(rows["opencitations"]["state"], "ok")
        self.assertEqual(rows["unpaywall"]["state"], "ok")
        # Problem rows precede unverified rows, which precede verified rows and missing optional.
        index_of = {r["backend"]: i for i, r in enumerate(report["rows"])}
        self.assertLess(index_of["serper"], index_of["tavily"])
        self.assertLess(index_of["tavily"], index_of["core"])
        self.assertLess(index_of["semantic-scholar"], index_of["openaire"])
        serialized = json.dumps(report, ensure_ascii=False)
        for secret_val in (core_val, serper_val, tav_val, oa_val, s2_val, pm_val, oc_val, mail_val):
            self.assertNotIn(secret_val, serialized)
        # Checking never writes or mutates the store.
        self.assertEqual(creds.load()["CORE_API_KEY"], core_val)

    def test_special_status_and_body_rules(self):
        from academic_http import HttpError

        cases = [
            ("pubmed", HttpError("HTTP 400: Invalid API key", status=400), "invalid"),
            ("pubmed", HttpError("HTTP 400: bad db parameter", status=400), "unverified"),
            ("tavily", HttpError('HTTP 400: {"detail":"Invalid api_key"}', status=400), "invalid"),
            ("tavily", HttpError("HTTP 400: query too long", status=400), "unverified"),
            ("unpaywall", HttpError("HTTP 422: bad email", status=422), "unverified"),
            ("unpaywall", HttpError("HTTP 403: forbidden", status=403), "invalid"),
            ("serper", HttpError('HTTP 403: {"message":"Not enough credits"}', status=403), "unverified"),
            ("serper", HttpError('HTTP 403: {"message":"Unauthorized."}', status=403), "invalid"),
            ("semantic-scholar", HttpError("HTTP 403: <html>Attention Required! Cloudflare</html>", status=403), "unverified"),
            ("core", HttpError("HTTP 403: exceeded your current quota", status=403), "unverified"),
            ("core", HttpError("HTTP 500: upstream down", status=500), "unverified"),
            ("core", RuntimeError("unexpected parser crash with value"), "unverified"),
        ]
        email_val, key_val = "person@example.org", "test-value-xyz"
        for backend, exc, expected in cases:
            with self.subTest(backend=backend, exc=str(exc)):
                def prober(name, value, timeout, _exc=exc, _target=backend):
                    if name == _target:
                        raise _exc
                    return b"{}"

                field_name = next(n for n in creds.SOURCES[backend]["any_of"])
                val = email_val if backend == "unpaywall" else key_val
                report = creds.check_credentials(overrides={field_name: val}, prober=prober)
                row = next(r for r in report["rows"] if r["backend"] == backend)
                self.assertEqual(row["state"], expected)

    def test_default_probe_timeout_is_12s_and_propagated(self):
        seen = []

        def prober(backend, value, timeout):
            seen.append(timeout)
            return b"{}"

        val = "default-timeout-key"
        creds.check_credentials(overrides={"CORE_API_KEY": val}, prober=prober)
        self.assertEqual(seen, [12.0])

    def test_format_errors_and_openaire_skip_online_and_keep_cache(self):
        core_bad, rt_val, bad_mail, rot_val = (
            "core key with space", "openaire-refresh-value", "not-an-email", "cached-rotated-value")
        cache = creds.STORE_DIR / "openaire_token_cache.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"refresh_token": rot_val}), encoding="utf-8")
        before_cache = cache.read_bytes()
        creds.save({
            "CORE_API_KEY": core_bad,
            "OPENAIRE_REFRESH_TOKEN": rt_val,
            "ACADEMIC_CONTACT_EMAIL": bad_mail,
        })
        calls = []

        def prober(backend, value, timeout):
            calls.append((backend, value))
            return b"{}"

        report = creds.check_credentials(prober=prober)
        rows = {r["backend"]: r for r in report["rows"]}
        self.assertEqual(rows["core"]["state"], "format_error")
        self.assertEqual(rows["openaire"]["state"], "stored_only")
        self.assertEqual(rows["unpaywall"]["state"], "format_error")
        self.assertEqual(calls, [])
        self.assertEqual(cache.read_bytes(), before_cache)
        self.assertEqual(creds.load()["CORE_API_KEY"], core_bad)
        self.assertNotIn(rt_val, json.dumps(report))

    def test_live_probe_uses_expected_urls_and_auth_and_parses_ncbi_error_body(self):
        import io
        import urllib.error

        from academic_http import HttpError

        seen = []
        marker = "probe-marker-credential-9z8y"

        class Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, n=-1):
                return b'{"ok":true}'

        def fake_urlopen(req, timeout=None):
            seen.append((req.full_url, dict(req.headers), req.get_method(), req.data))
            return Resp()

        with mock.patch("urllib.request.urlopen", fake_urlopen), mock.patch("time.sleep"), \
                mock.patch.dict("academic_http.HOST_RATES", {}, clear=True):
            for backend in ("core", "serper", "tavily", "openalex", "semantic-scholar",
                            "opencitations"):
                creds._live_probe(backend, marker, timeout=2.0)
            # Unpaywall takes an email value; still verify host + param shape.
            creds._live_probe("unpaywall", "person@example.org", timeout=2.0)
            self.assertTrue(all(url.startswith("https://") for url, _, _, _ in seen))
            by_host = {urllib.parse.urlsplit(url).hostname: (url, hdrs, method, data)
                       for url, hdrs, method, data in seen}

            def header(backend_host, name):
                hdrs = by_host[backend_host][1]
                return next(v for k, v in hdrs.items() if k.lower() == name.lower())

            self.assertIn("api.core.ac.uk", by_host)
            self.assertEqual(header("api.core.ac.uk", "Authorization"), f"Bearer {marker}")
            self.assertEqual(header("google.serper.dev", "X-API-KEY"), marker)
            self.assertEqual(by_host["google.serper.dev"][2], "POST")
            self.assertEqual(by_host["api.tavily.com"][2], "POST")
            self.assertIn(marker, by_host["api.openalex.org"][0])
            self.assertEqual(header("api.semanticscholar.org", "x-api-key"), marker)
            self.assertIn("api.opencitations.net", by_host)
            self.assertIn("api.unpaywall.org", by_host)

            def fail_urlopen(req, timeout=None):
                url = req.full_url
                raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, io.BytesIO(b'{"bad":"' + marker.encode() + b'"}'))

            with mock.patch("urllib.request.urlopen", fail_urlopen):
                for backend in ("core", "serper", "tavily", "openalex", "semantic-scholar",
                                "opencitations"):
                    with self.subTest(backend=backend):
                        with self.assertRaises(HttpError) as caught:
                            creds._live_probe(backend, marker, timeout=2.0)
                        self.assertEqual(caught.exception.status, 401)
                        self.assertNotIn(marker, str(caught.exception))

            def ncbi_xml_error(req, timeout=None):
                return type("R", (), {
                    "__enter__": lambda self: self,
                    "__exit__": lambda self, *a: False,
                    "read": lambda self, n=-1: b"<eSearchResult><ERROR>Invalid API key</ERROR></eSearchResult>",
                    "status": 200,
                })()

            with mock.patch("urllib.request.urlopen", ncbi_xml_error):
                with self.assertRaises(HttpError) as caught:
                    creds._live_probe("pubmed", marker, timeout=2.0)
                self.assertEqual(caught.exception.status, 400)


if __name__ == "__main__":
    unittest.main()
