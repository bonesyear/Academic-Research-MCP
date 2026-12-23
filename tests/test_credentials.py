"""Credential seam: store round-trip, env overlay, tool-level availability.

Availability is tool-level because tavily works keyless for search and extract only;
a per-backend boolean would report tavily_crawl as usable with no credentials.
Run: python -m unittest tests.test_credentials -v   (vendored CPython 3.12)
"""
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


if __name__ == "__main__":
    unittest.main()
