"""OBS-1: a subgoal with no surviving backend must never claim coverage.

`keep` is built from primary backends only, so a subgoal satisfied purely by fallbacks lost
every backend even when nothing was dropped — and stayed covered=true.
Run: python -m unittest tests.test_routing_budget -v   (vendored CPython 3.12)
"""
import unittest

import academic_routing as routing

QUESTIONS = (
    "transformer 在医学影像中的最新进展",
    "10.1234/abc 的开放全文与元数据",
    "最新政策对高校科研经费的影响",
    "CRISPR 脱靶效应的系统综述",
)


class BudgetCoverage(unittest.TestCase):
    def _subgoal(self, backends):
        return {"id": "probe", "backends": list(backends), "covered": True, "note": ""}

    def test_a_subgoal_satisfied_only_by_fallbacks_is_uncovered(self):
        subgoals = [self._subgoal(["tavily"])]
        assumptions = []
        routing._apply_budget(
            [{"backend": "openalex"}], [{"backend": "tavily"}], subgoals, 2, assumptions
        )
        self.assertEqual(subgoals[0]["backends"], [])
        self.assertFalse(subgoals[0]["covered"])
        self.assertIn("tavily", subgoals[0]["note"])
        self.assertNotIn("beyond max_backends", subgoals[0]["note"])
        self.assertEqual(assumptions, [])

    def test_a_dropped_backend_still_marks_the_subgoal_uncovered(self):
        subgoals = [self._subgoal(["arxiv"])]
        routing._apply_budget(
            [{"backend": "openalex"}, {"backend": "arxiv"}], [], subgoals, 1, []
        )
        self.assertFalse(subgoals[0]["covered"])
        self.assertIn("beyond max_backends=1", subgoals[0]["note"])

    def test_a_covered_subgoal_keeps_its_backend(self):
        subgoals = [self._subgoal(["openalex"])]
        routing._apply_budget([{"backend": "openalex"}], [], subgoals, 2, [])
        self.assertEqual(subgoals[0]["backends"], ["openalex"])
        self.assertTrue(subgoals[0]["covered"])
        self.assertEqual(subgoals[0]["note"], "")

    def test_no_real_plan_claims_coverage_without_a_backend(self):
        checked = 0
        for question in QUESTIONS:
            for max_backends in (1, 2, 3):
                plan = routing.build_plan(question=question, max_backends=max_backends)
                if "error" in plan:
                    continue
                for goal in plan["subgoals"]:
                    checked += 1
                    if not goal["backends"]:
                        self.assertFalse(goal["covered"], (question, max_backends, goal["id"]))
        self.assertGreater(checked, 0)


if __name__ == "__main__":
    unittest.main()
