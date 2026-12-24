"""Unconfigured semantics: structured credential state, plan availability, guard order (D1-D9).

Run: python -m unittest tests.test_unconfigured -v   (vendored CPython 3.12)
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mcp.types as types

import academic_credentials as creds
import academic_research_mcp_server as server
from academic_research_mcp_server import AcademicGateway, ToolRoute, BACKENDS


def make_gateway():
    """13 fake specs; __init__ builds BackendState only, no subprocess (start() not called)."""
    return AcademicGateway({name: {"command": "x"} for name in BACKENDS})


def payload(result):
    assert result.isError is True
    return json.loads(result.content[0].text)


class StoreIsolation:
    """Redirect the credential store into a temp dir and start from an empty environment."""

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
        super().setUp()


class SourceMetadata(StoreIsolation, unittest.TestCase):
    def test_every_backend_has_a_row(self):
        self.assertEqual(set(creds.SOURCES), set(BACKENDS))

    def test_crossref_needs_no_credential_at_all(self):
        info = creds.source_info("crossref")
        self.assertEqual(info["kind"], "none")
        self.assertEqual(info["env"], ())
        self.assertTrue(info["email_helps"])

    def test_nothing_offers_a_variable_no_adapter_reads(self):
        self.assertNotIn("CROSSREF_MAILTO", creds.writable_names())
        for spec in creds.SOURCES.values():
            self.assertNotIn("CROSSREF_MAILTO", spec.get("any_of", ()))

    def test_every_required_source_carries_an_apply_url(self):
        for name, spec in creds.SOURCES.items():
            if spec.get("required"):
                self.assertTrue(spec["apply_url"], name)

    def test_writable_names_cover_the_contact_email_and_each_primary_name(self):
        names = creds.writable_names()
        self.assertIn(creds.CONTACT_EMAIL_ENV, names)
        for spec in creds.SOURCES.values():
            if spec.get("any_of"):
                self.assertIn(spec["any_of"][0], names)
        self.assertNotIn("UNPAYWALL_EMAIL", names)  # the page writes the canonical name only

    def test_zero_credential_states_per_source(self):
        states = creds.availability({name: name for name in creds.SOURCES})
        self.assertEqual(
            {name: entry["state"] for name, entry in states.items()},
            {
                "openalex": "degraded", "semantic-scholar": "degraded", "pubmed": "degraded",
                "arxiv": "ready", "crossref": "ready", "core": "unconfigured",
                "europepmc": "ready", "openaire": "degraded", "datacite": "ready",
                "unpaywall": "unconfigured", "opencitations": "degraded",
                "tavily": "unconfigured", "serper": "unconfigured",
            },
        )


class DispatchBackstop(StoreIsolation, unittest.IsolatedAsyncioTestCase):
    def _gateway(self, backend="core", tool="core_search", ready=True):
        gw = make_gateway()
        gw._started = True  # skip start(): no subprocess
        state = gw.backends[backend]
        state.status = "ready" if ready else "unavailable"
        state.detail = "3 tools available" if ready else "RuntimeError: key is not configured"
        state.session = mock.AsyncMock()
        state.session.call_tool.return_value = types.CallToolResult(
            content=[types.TextContent(type="text", text="ok")]
        )
        gw.routes[tool] = ToolRoute(backend=backend, remote_name="search")
        return gw, state

    async def test_unconfigured_tool_returns_a_structured_state_with_zero_upstream_calls(self):
        gw, state = self._gateway()
        creds.save({"TAVILY_API_KEY": "tvly-secret"})
        result = await gw.call_tool("core_search", {"query": "x"})
        state.session.call_tool.assert_not_awaited()
        body = payload(result)
        self.assertEqual(body["source"], "academic_credentials")
        self.assertEqual(body["status"], "unconfigured")
        self.assertEqual(body["missing"], ["CORE_API_KEY"])
        self.assertEqual(body["apply_url"], "https://core.ac.uk/services/api")
        self.assertIn("academic_setup.py", body["setup_command"])
        self.assertIn("&step=form", body["message"])
        self.assertTrue(body["credentials_path"].endswith("credentials.json"))
        self.assertNotIn("tvly-secret", json.dumps(body))

    async def test_backend_that_cannot_start_without_a_credential_is_still_unconfigured(self):
        gw, state = self._gateway(ready=False)
        body = payload(await gw.call_tool("core_search", {}))
        self.assertEqual(body["status"], "unconfigured")
        self.assertEqual(body["backend_status"], "unavailable")
        state.session.call_tool.assert_not_awaited()

    async def test_anonymous_tools_dispatch_while_their_siblings_are_blocked(self):
        gw, state = self._gateway(backend="tavily", tool="tavily_search")
        result = await gw.call_tool("tavily_search", {})
        self.assertFalse(result.isError)
        state.session.call_tool.assert_awaited_once()

        gw2, state2 = self._gateway(backend="tavily", tool="tavily_crawl")
        body = payload(await gw2.call_tool("tavily_crawl", {}))
        self.assertEqual(body["status"], "unconfigured")
        self.assertEqual(body["missing"], ["TAVILY_API_KEY"])
        state2.session.call_tool.assert_not_awaited()

    async def test_guards_keep_precedence_over_the_backstop(self):
        gw, state = self._gateway()
        with mock.patch.object(server, "ROUTE_ENFORCE", True):
            body = payload(await gw.call_tool("core_search", {}))
        self.assertEqual(body["error_code"], "ROUTE_REQUIRED")
        state.session.call_tool.assert_not_awaited()

    async def test_a_guarded_unconfigured_call_still_consumes_its_call_budget(self):
        gw, state = self._gateway()
        gw._register_plan({
            "plan_id": "plan_x", "primary": [{"backend": "core"}], "fallbacks": [],
            "avoid": [], "max_backends": 2, "max_calls": 3,
        })
        with mock.patch.object(server, "ROUTE_ENFORCE", True):
            body = payload(await gw.call_tool("core_search", {"plan_id": "plan_x"}))
        self.assertEqual(body["status"], "unconfigured")
        self.assertEqual(gw.plans["plan_x"]["used_calls"], 1)
        state.session.call_tool.assert_not_awaited()

    async def test_a_required_credential_saved_after_startup_requires_a_restart(self):
        gw, state = self._gateway()
        creds.save({"CORE_API_KEY": "k"})
        body = payload(await gw.call_tool("core_search", {}))
        self.assertEqual(body["status"], "restart_required")
        self.assertEqual(body["missing"], ["CORE_API_KEY"])
        state.session.call_tool.assert_not_awaited()

    async def test_an_optional_credential_saved_after_startup_does_not_block(self):
        gw, state = self._gateway(backend="openalex", tool="openalex_search_works")
        creds.save({"OPENALEX_API_KEY": "k"})
        result = await gw.call_tool("openalex_search_works", {})
        self.assertFalse(result.isError)
        state.session.call_tool.assert_awaited_once()


class PlanAvailability(StoreIsolation, unittest.IsolatedAsyncioTestCase):
    async def _plan(self, gw, question="transformer 在医学影像中的最新进展"):
        result = await gw.call_tool("academic_route", {"question": question})
        return json.loads(result.content[0].text)

    async def test_plan_id_and_allocation_are_identical_across_credential_states(self):
        gw = make_gateway()
        gw._started = True
        gw.routes["core_search"] = ToolRoute("core", "search")
        gw.routes["arxiv_search_papers"] = ToolRoute("arxiv", "search_papers")
        empty = await self._plan(gw)
        creds.save({"CORE_API_KEY": "k"})
        full = await self._plan(gw)
        self.assertEqual(empty["plan_id"], full["plan_id"])
        self.assertEqual(empty["subgoals"], full["subgoals"])
        self.assertEqual(empty["primary"], full["primary"])
        self.assertEqual(empty["tool_availability"]["core_search"]["state"], "unconfigured")
        self.assertEqual(full["tool_availability"]["core_search"]["state"], "ready")
        self.assertEqual(
            empty["tool_availability"]["core_search"]["apply_url"],
            "https://core.ac.uk/services/api",
        )

    async def test_a_backend_without_registered_tools_is_reported_with_its_fix_path(self):
        gw = make_gateway()
        gw._started = True
        gw.backends["serper"].status = "unavailable"
        gw.backends["serper"].detail = "module threw at load"
        plan = await self._plan(gw)
        entry = plan["unavailable_backends"]["serper"]
        self.assertEqual(entry["status"], "unavailable")
        self.assertEqual(entry["credential_state"], "unconfigured")
        self.assertEqual(entry["apply_url"], "https://serper.dev/")


class StatusSeparation(StoreIsolation, unittest.TestCase):
    def test_status_reports_credential_state_separately_from_process_health(self):
        gw = make_gateway()
        gw.backends["core"].status = "ready"
        gw.backends["core"].detail = "3 tools available"
        status = gw.status()
        self.assertEqual(status["backends"]["core"]["status"], "ready")
        self.assertEqual(status["backends"]["core"]["credential_state"], "unconfigured")
        self.assertEqual(status["backends"]["core"]["missing"], ["CORE_API_KEY"])
        self.assertEqual(status["backends"]["crossref"]["credential_state"], "ready")
        self.assertEqual(
            status["backends"]["tavily"]["anonymous_tools"],
            ["tavily_search", "tavily_extract"],
        )
        self.assertIn("credential_note", status)


if __name__ == "__main__":
    unittest.main()
