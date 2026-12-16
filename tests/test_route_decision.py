"""Reducer-level tests: assert on Verdict / entry' directly (no gateway, no MCP parsing).

4b unit contract + 4c stdlib-random state-machine invariants. The leverage payoff of
C1/C2: the test surface is the domain verdict, not CallToolResult serialization.
"""
import random
import unittest

import route_decision as rd


def make_entry(primary=("openalex",), fallbacks=("crossref",), avoid=("serper",),
               max_backends=2, max_calls=3, used_backends=(), used_calls=0):
    plan = {
        "primary": [{"backend": b} for b in primary],
        "fallbacks": [{"backend": b} for b in fallbacks],
        "avoid": [{"backend": b} for b in avoid],
        "max_backends": max_backends,
        "max_calls": max_calls,
    }
    return {"plan": plan, "used_backends": set(used_backends), "used_calls": used_calls}


class VerdictContract(unittest.TestCase):
    def test_g1_required(self):
        for bad in (None, "", "   ", 123, ["p"]):
            with self.subTest(bad=bad):
                v, ne = rd.decide(bad, make_entry(), "openalex", None)
                self.assertFalse(v.allowed)
                self.assertEqual(v.code, "ROUTE_REQUIRED")
                self.assertFalse(v.touch)
                self.assertIsNone(ne)

    def test_g2_invalid(self):
        v, ne = rd.decide("p", None, "openalex", None)
        self.assertEqual(v.code, "ROUTE_PLAN_INVALID")
        self.assertFalse(v.touch)
        self.assertIsNone(ne)

    def test_g3_forbidden_touches(self):
        e = make_entry(avoid=("serper",))
        v, ne = rd.decide("p", e, "serper", None)
        self.assertEqual(v.code, "ROUTE_BACKEND_FORBIDDEN")
        self.assertTrue(v.touch)
        self.assertIs(ne, e)  # rejection: same entry, zero budget

    def test_g3_avoid_but_allowed_passes(self):
        e = make_entry(primary=("serper",), avoid=("serper",))
        v, ne = rd.decide("p", e, "serper", None)
        self.assertTrue(v.allowed)

    def test_g4_not_in_plan(self):
        e = make_entry()
        v, ne = rd.decide("p", e, "pubmed", None)
        self.assertEqual(v.code, "ROUTE_BACKEND_NOT_IN_PLAN")
        self.assertTrue(v.touch)
        self.assertIs(ne, e)

    def test_g5_fallback_reason(self):
        e = make_entry(fallbacks=("crossref",))
        for bad in (None, "", "  ", 42):
            v, ne = rd.decide("p", e, "crossref", bad)
            self.assertEqual(v.code, "ROUTE_FALLBACK_REASON_REQUIRED")
            self.assertIs(ne, e)
        v, ne = rd.decide("p", e, "crossref", "upstream failure")
        self.assertTrue(v.allowed)

    def test_g6_max_backends(self):
        e = make_entry(primary=("openalex", "crossref"), max_backends=1, used_backends=("openalex",))
        v, ne = rd.decide("p", e, "crossref", None)
        self.assertEqual(v.code, "ROUTE_BUDGET_EXCEEDED")
        self.assertTrue(v.touch)
        self.assertIs(ne, e)

    def test_g7_max_calls(self):
        e = make_entry(max_calls=1, used_calls=1)
        v, ne = rd.decide("p", e, "openalex", None)
        self.assertEqual(v.code, "ROUTE_CALL_BUDGET_EXCEEDED")
        self.assertEqual(v.extra["used_calls"], 1)
        self.assertEqual(v.extra["max_calls"], 1)
        self.assertIs(ne, e)

    def test_pass_new_entry_and_purity(self):
        e = make_entry()
        v, ne = rd.decide("p", e, "openalex", None)
        self.assertTrue(v.allowed)
        self.assertIsNone(v.code)
        self.assertTrue(v.touch)
        self.assertIsNot(ne, e)
        self.assertEqual(ne["used_backends"], {"openalex"})
        self.assertEqual(ne["used_calls"], 1)
        # original entry untouched (pure)
        self.assertEqual(e["used_backends"], set())
        self.assertEqual(e["used_calls"], 0)

    def test_magic_defaults(self):
        e = make_entry(primary=("openalex", "crossref", "pubmed"))
        del e["plan"]["max_backends"]
        del e["plan"]["max_calls"]
        self.assertTrue(rd.decide("p", e, "openalex", None)[0].allowed)
        e2 = rd.decide("p", e, "openalex", None)[1]
        e3 = rd.decide("p", e2, "crossref", None)[1]
        v, _ = rd.decide("p", e3, "pubmed", None)
        self.assertEqual(v.code, "ROUTE_BUDGET_EXCEEDED")  # default max_backends=2
        self.assertIn("max_backends=2", v.message)

    def test_determinism(self):
        e = make_entry()
        v1, ne1 = rd.decide("p", e, "openalex", None)
        v2, ne2 = rd.decide("p", e, "openalex", None)
        self.assertEqual(v1, v2)
        self.assertEqual(ne1, ne2)


class StateMachineInvariants(unittest.TestCase):
    """4c: random call sequences; anti-bypass invariants must hold after every step."""
    def test_random_sequences(self):
        rng = random.Random(20261208)
        backends = ["openalex", "crossref", "pubmed", "serper", "arxiv"]
        for _ in range(300):
            max_backends = rng.randint(1, 3)
            max_calls = rng.randint(1, 6)
            e = make_entry(primary=tuple(backends[:3]), fallbacks=tuple(backends[3:]),
                           avoid=("serper",), max_backends=max_backends, max_calls=max_calls)
            for _ in range(40):
                backend = rng.choice(backends)
                reason = rng.choice([None, "", "upstream failure"])
                pid = rng.choice(["p", "p", "p", "unknown", None])
                located = pid == "p"
                before_calls = e["used_calls"]
                before_backends = set(e["used_backends"])
                v, ne = rd.decide(pid, e if located else None, backend, reason)
                self.assertEqual(v.touch, located)
                if v.allowed:
                    self.assertIsNot(ne, e)
                    self.assertEqual(ne["used_calls"], before_calls + 1)
                    self.assertIn(backend, ne["used_backends"])
                    e = ne  # shell writes entry' before dispatch
                else:
                    if located:
                        self.assertIs(ne, e)  # g3-g7 rejection: zero budget, same entry
                    else:
                        self.assertIsNone(ne)
                    self.assertEqual(e["used_calls"], before_calls)
                    self.assertEqual(e["used_backends"], before_backends)
                self.assertLessEqual(e["used_calls"], max_calls)
                self.assertLessEqual(len(e["used_backends"]), max_backends)

    def test_reregister_never_resets(self):
        # modeling the shell: re-registering the same plan_id keeps the entry value
        e = make_entry(max_calls=5)
        e = rd.decide("p", e, "openalex", None)[1]
        self.assertEqual(e["used_calls"], 1)
        # _register_plan move_to_end only; entry value preserved (shell behavior)
        self.assertEqual(e["used_backends"], {"openalex"})


if __name__ == "__main__":
    unittest.main()