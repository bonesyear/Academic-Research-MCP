"""Characterization tests: pin CURRENT _guard_check / _register_plan behavior.

Written BEFORE the C1/C2 refactor as the safety net. Asserts go through the MCP
CallToolResult JSON (the current leak); after extraction they port to Verdict/entry'.
Run: python -m unittest discover -s tests -t . -v   (vendored CPython 3.12)
"""
import asyncio
import json
import unittest
from unittest import mock

import mcp.types as types

import academic_research_mcp_server as server
from academic_research_mcp_server import AcademicGateway, ToolRoute, BACKENDS


def make_gateway():
    """13 fake specs; __init__ builds BackendState only, no subprocess (start() not called)."""
    return AcademicGateway({name: {"command": "x"} for name in BACKENDS})


def make_plan(plan_id="plan_test", primary=("openalex",), fallbacks=("crossref",),
              avoid=("serper",), max_backends=2, max_calls=3):
    return {
        "plan_id": plan_id,
        "primary": [{"backend": b} for b in primary],
        "fallbacks": [{"backend": b} for b in fallbacks],
        "avoid": [{"backend": b} for b in avoid],
        "max_backends": max_backends,
        "max_calls": max_calls,
    }


def err_payload(result):
    assert result.isError is True
    return json.loads(result.content[0].text)


class GuardCharacterization(unittest.TestCase):
    def setUp(self):
        self.gw = make_gateway()

    def reg(self, plan):
        self.gw._register_plan(plan)
        return plan["plan_id"]

    def guard(self, backend, plan_id, reason=None):
        return self.gw._guard_check(backend, plan_id, reason)

    # --- g1 ROUTE_REQUIRED ---
    def test_g1_missing_plan_id(self):
        self.reg(make_plan())
        for bad in (None, "", "   ", 123, ["plan_test"]):
            with self.subTest(bad=bad):
                p = err_payload(self.guard("openalex", bad))
                self.assertEqual(p["error_code"], "ROUTE_REQUIRED")
                self.assertEqual(p["message"],
                    "plan_id is required. Call academic_route first to obtain a registered "
                    "plan_id, then pass it with this backend call.")
                self.assertEqual(p["backend"], "openalex")
        # g1 rejection does not touch LRU nor budget
        self.assertEqual(list(self.gw.plans.keys()), ["plan_test"])
        self.assertEqual(self.gw.plans["plan_test"]["used_calls"], 0)

    # --- g2 ROUTE_PLAN_INVALID ---
    def test_g2_unregistered(self):
        self.reg(make_plan(plan_id="plan_a"))
        p = err_payload(self.guard("openalex", "plan_nope"))
        self.assertEqual(p["error_code"], "ROUTE_PLAN_INVALID")
        self.assertEqual(p["message"],
            "plan_id is not registered (unknown, forged, or evicted). Call "
            "academic_route to register a current plan; plans do not survive a "
            "gateway restart.")
        self.assertEqual(list(self.gw.plans.keys()), ["plan_a"])  # no touch

    # --- g3 ROUTE_BACKEND_FORBIDDEN ---
    def test_g3_avoid(self):
        pid = self.reg(make_plan(avoid=("serper",)))
        p = err_payload(self.guard("serper", pid))
        self.assertEqual(p["error_code"], "ROUTE_BACKEND_FORBIDDEN")
        self.assertEqual(p["message"],
            "Backend 'serper' is in this plan's avoid list and not an allowed "
            "route. Choose a primary/fallback backend from the plan.")
        self.assertEqual(self.gw.plans[pid]["used_calls"], 0)  # zero budget

    def test_g3_avoid_but_allowed_is_not_forbidden(self):
        # serper in avoid AND in primary -> allowed wins, not forbidden
        pid = self.reg(make_plan(primary=("serper",), avoid=("serper",)))
        self.assertIsNone(self.guard("serper", pid))

    # --- g4 ROUTE_BACKEND_NOT_IN_PLAN ---
    def test_g4_not_in_plan(self):
        pid = self.reg(make_plan())
        p = err_payload(self.guard("pubmed", pid))
        self.assertEqual(p["error_code"], "ROUTE_BACKEND_NOT_IN_PLAN")
        self.assertEqual(p["message"],
            "Backend 'pubmed' is not in this plan's primary/fallbacks. Re-plan "
            "with academic_route if a different backend is genuinely needed.")
        self.assertEqual(self.gw.plans[pid]["used_calls"], 0)

    # --- g5 ROUTE_FALLBACK_REASON_REQUIRED ---
    def test_g5_fallback_needs_reason(self):
        pid = self.reg(make_plan(fallbacks=("crossref",)))
        for bad in (None, "", "   ", 42):
            with self.subTest(bad=bad):
                p = err_payload(self.guard("crossref", pid, bad))
                self.assertEqual(p["error_code"], "ROUTE_FALLBACK_REASON_REQUIRED")
                self.assertEqual(p["message"],
                    "Backend 'crossref' is a fallback; a non-empty route_reason is "
                    "required (upstream failure, insufficient coverage, or cross-check).")
        self.assertIsNone(self.guard("crossref", pid, "upstream failure"))

    # --- g6 ROUTE_BUDGET_EXCEEDED (distinct backends) ---
    def test_g6_max_backends(self):
        pid = self.reg(make_plan(primary=("openalex", "crossref"), max_backends=1))
        self.assertIsNone(self.guard("openalex", pid))
        p = err_payload(self.guard("crossref", pid))
        self.assertEqual(p["error_code"], "ROUTE_BUDGET_EXCEEDED")
        self.assertEqual(p["message"],
            "Adding backend 'crossref' would exceed this plan's max_backends=1 "
            "(already used: ['openalex']). Stop or re-plan.")
        self.assertEqual(self.gw.plans[pid]["used_backends"], {"openalex"})

    def test_g6_same_backend_repeat_not_distinct(self):
        pid = self.reg(make_plan(primary=("openalex",), max_backends=1, max_calls=5))
        self.assertIsNone(self.guard("openalex", pid))
        self.assertIsNone(self.guard("openalex", pid))  # already used, no distinct increase
        self.assertEqual(self.gw.plans[pid]["used_calls"], 2)

    # --- g7 ROUTE_CALL_BUDGET_EXCEEDED (total calls) ---
    def test_g7_max_calls(self):
        pid = self.reg(make_plan(primary=("openalex",), max_calls=1))
        self.assertIsNone(self.guard("openalex", pid))
        p = err_payload(self.guard("openalex", pid))
        self.assertEqual(p["error_code"], "ROUTE_CALL_BUDGET_EXCEEDED")
        self.assertEqual(p["used_calls"], 1)
        self.assertEqual(p["max_calls"], 1)
        self.assertEqual(p["message"],
            "Backend 'openalex' call would exceed this plan's server-bound "
            "max_calls=1 (used_calls=1). Stop calling backends "
            "and synthesize the answer from evidence already gathered; note unfinished "
            "items. Do not re-plan to expand the budget or bypass via host tools. "
            "A guard rejection is not an upstream failure or a real call success.")
        self.assertEqual(self.gw.plans[pid]["used_calls"], 1)  # rejection occupies none

    # --- pass + record-before-dispatch ---
    def test_pass_records_before_dispatch(self):
        pid = self.reg(make_plan())
        self.assertIsNone(self.guard("openalex", pid))
        entry = self.gw.plans[pid]
        self.assertEqual(entry["used_backends"], {"openalex"})
        self.assertEqual(entry["used_calls"], 1)  # recorded inside guard, before any dispatch

    # --- magic defaults preserved (Q1=a) ---
    def test_magic_defaults(self):
        plan = make_plan(primary=("openalex", "crossref", "pubmed"))
        del plan["max_backends"]
        del plan["max_calls"]
        pid = self.reg(plan)
        self.assertIsNone(self.guard("openalex", pid))
        self.assertIsNone(self.guard("crossref", pid))
        p = err_payload(self.guard("pubmed", pid))  # default max_backends=2
        self.assertEqual(p["error_code"], "ROUTE_BUDGET_EXCEEDED")
        self.assertIn("max_backends=2", p["message"])

    def test_magic_default_max_calls_3(self):
        plan = make_plan(primary=("openalex",))
        del plan["max_calls"]
        pid = self.reg(plan)
        for _ in range(3):
            self.assertIsNone(self.guard("openalex", pid))
        p = err_payload(self.guard("openalex", pid))  # default max_calls=3
        self.assertEqual(p["error_code"], "ROUTE_CALL_BUDGET_EXCEEDED")
        self.assertEqual(p["max_calls"], 3)

    # --- re-register no reset ---
    def test_reregister_no_reset(self):
        pid = self.reg(make_plan(max_calls=5))
        self.assertIsNone(self.guard("openalex", pid))
        self.gw._register_plan(make_plan(plan_id=pid, max_calls=5))  # same plan_id
        entry = self.gw.plans[pid]
        self.assertEqual(entry["used_calls"], 1)
        self.assertEqual(entry["used_backends"], {"openalex"})

    # --- eviction invalidates ---
    def test_eviction(self):
        for i in range(server.MAX_REGISTERED_PLANS + 1):
            self.reg(make_plan(plan_id=f"plan_{i}"))
        self.assertNotIn("plan_0", self.gw.plans)  # oldest evicted
        self.assertIn(f"plan_{server.MAX_REGISTERED_PLANS}", self.gw.plans)
        p = err_payload(self.guard("openalex", "plan_0"))
        self.assertEqual(p["error_code"], "ROUTE_PLAN_INVALID")

    # --- LRU touch semantics ---
    def test_lru_touch_on_rejection(self):
        self.reg(make_plan(plan_id="A"))
        self.reg(make_plan(plan_id="B"))
        self.assertEqual(list(self.gw.plans.keys()), ["A", "B"])
        err_payload(self.guard("pubmed", "A"))  # g4 rejection AFTER g1+g2 -> still touches
        self.assertEqual(list(self.gw.plans.keys()), ["B", "A"])

    def test_lru_no_touch_on_g1_g2(self):
        self.reg(make_plan(plan_id="A"))
        self.reg(make_plan(plan_id="B"))
        self.guard("openalex", None)        # g1
        self.guard("openalex", "unknown")   # g2
        self.assertEqual(list(self.gw.plans.keys()), ["A", "B"])

    def test_lru_touch_on_pass(self):
        self.reg(make_plan(plan_id="A"))
        self.reg(make_plan(plan_id="B"))
        self.assertIsNone(self.guard("openalex", "A"))
        self.assertEqual(list(self.gw.plans.keys()), ["B", "A"])


class EnforceWiring(unittest.IsolatedAsyncioTestCase):
    """call_tool ROUTE_ENFORCE toggle (wiring unchanged by refactor; pins guard integration)."""
    def _ready_gateway(self):
        gw = make_gateway()
        gw._started = True  # skip start(): no subprocess
        st = gw.backends["openalex"]
        st.status = "ready"
        st.session = mock.AsyncMock()
        st.session.call_tool.return_value = types.CallToolResult(
            content=[types.TextContent(type="text", text="ok")])
        gw.routes["openalex_search_works"] = ToolRoute(backend="openalex", remote_name="search_works")
        return gw, st

    async def test_enforce_off_skips_guard(self):
        gw, st = self._ready_gateway()
        with mock.patch.object(server, "ROUTE_ENFORCE", False):
            res = await gw.call_tool("openalex_search_works", {"search": "x"})  # no plan_id
        st.session.call_tool.assert_awaited_once()
        self.assertFalse(res.isError)

    async def test_enforce_on_requires_plan(self):
        gw, st = self._ready_gateway()
        with mock.patch.object(server, "ROUTE_ENFORCE", True):
            res = await gw.call_tool("openalex_search_works", {"search": "x"})  # no plan_id
        st.session.call_tool.assert_not_awaited()
        self.assertTrue(res.isError)
        self.assertEqual(err_payload(res)["error_code"], "ROUTE_REQUIRED")

    async def test_meta_params_stripped(self):
        gw, st = self._ready_gateway()
        gw._register_plan(make_plan())
        with mock.patch.object(server, "ROUTE_ENFORCE", True):
            await gw.call_tool("openalex_search_works",
                               {"search": "x", "plan_id": "plan_test", "route_reason": "r"})
        forwarded = st.session.call_tool.await_args.args[1]
        self.assertNotIn("plan_id", forwarded)
        self.assertNotIn("route_reason", forwarded)
        self.assertEqual(forwarded, {"search": "x"})


if __name__ == "__main__":
    unittest.main()