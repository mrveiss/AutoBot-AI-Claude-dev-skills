"""Start-CI paths use the canonical ci.yml dispatch, never the sync workflow's removed start input; `--dispatch` on a
cancelled-only head opens a new generation (dev-skills #100)."""
import os
import unittest

from pr_coordinator_dispatch_test import BASE, HEAD, PC, Base, mkpr

CANCELLED = [{"id": 1, "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "cancelled"}]


class StartSuiteDispatch(Base):
    def test_start_suite_posts_ci_yml_with_canonical_inputs(self):
        seen, log = {}, []
        PC.start_suite_dispatch(7, mkpr(), seen, log, [])
        inputs = {"inputs[pr_number]": "7", "inputs[head_sha]": HEAD, "inputs[base_sha]": BASE}
        self.assertEqual(self.posts, [("ci.yml", "issue-7-x", inputs), ("no-commit-trailers.yml", "issue-7-x", inputs)])
        self.assertTrue(any(isinstance(v, dict) for v in seen.values()))

    def test_unreadable_merge_base_dispatches_nothing(self):
        self.base, log = "", []
        PC.start_suite_dispatch(7, mkpr(), {}, log, [])
        self.assertEqual(self.posts, [])
        self.assertTrue(any("merge base unreadable" in l for l in log))

    def test_skip_ci_head_start_uses_dispatch_not_the_sync_workflow(self):
        PC.sh = lambda *a, **k: ("[skip ci] x" if "/commits/" in " ".join(a) else self.sh(*a, **k))
        PC.start_ci_or_report(7, {**mkpr(), "total": 1}, "#7 " + HEAD[:9] + " WAIT", {}, [], [])
        self.assertEqual(self.dispatched(), list(PC.SUITE_WORKFLOWS))
        self.assertFalse([c for c in self.calls if "sync-branches-with-main.yml" in " ".join(c)])

    def test_recheck_start_uses_dispatch_not_the_sync_workflow(self):
        PC.RECHECK[str(7)] = HEAD[:9]
        self.addCleanup(PC.RECHECK.pop, "7", None)
        PC._recheck_step(7, mkpr(), ["1\tcompleted\tfailure"], False, {}, [])
        self.assertEqual(self.dispatched(), list(PC.SUITE_WORKFLOWS))

    def test_kill_switch_dispatches_nothing(self):
        os.environ["PR_COORDINATOR_DISPATCH"] = "0"
        PC.start_suite_dispatch(7, mkpr(), {}, [], [])
        self.assertEqual(self.posts, [])

    def test_unavailable_marker_and_undispatchable_ref_dispatch_nothing(self):
        PC.start_suite_dispatch(7, mkpr(), {f"7:dispatch-unavailable:{HEAD}": 1}, [], [])
        self.dispatchable = False
        PC.start_suite_dispatch(7, mkpr(), {}, [], [])
        self.assertEqual(self.posts, [])

    def test_422_pages_attention_and_recheck_passes_the_real_list(self):
        self.post_result = (1, "", "HTTP 422 Unprocessable")
        att = []
        PC.RECHECK["7"] = HEAD[:9]
        self.addCleanup(PC.RECHECK.pop, "7", None)
        PC._recheck_step(7, mkpr(), ["1\tcompleted\tfailure"], False, {}, [], False, att)
        self.assertTrue(att and att[0]["kind"] == "no-ci")


class CancelledOnlyHead(Base):
    def setUp(self):
        super().setUp()
        self._gate = PC.ci_gate_text
    def test_bump_is_not_persisted_and_tick_starts_nothing_more(self):
        self.runs, seen = CANCELLED, {}
        PC.dispatch_ci(7, mkpr(), seen, [], [], seen.get(f"7:dispatch-gen:{HEAD}", 0))   # an earlier tick (gen 0)
        PC.dispatch_ci(7, mkpr(), seen, [], [], PC._cancelled_only_generation(7, mkpr(), seen))   # --dispatch
        self.assertEqual(seen.get(f"7:dispatch-gen:{HEAD}", 0), 0)
        PC.dispatch_ci(7, mkpr(), seen, [], [], seen.get(f"7:dispatch-gen:{HEAD}", 0))   # the tick path again
        self.assertEqual(self.dispatched().count("ci.yml"), 1)

    def test_red_or_conflicting_head_is_not_bumped(self):
        self.runs, seen = CANCELLED, {}
        self.assertTrue(PC._bump_barred(7, mkpr(mergeStateStatus="DIRTY"), seen))
        PC.ci_gate_text = lambda *a: "RED x"
        self.addCleanup(setattr, PC, "ci_gate_text", self._gate)
        self.assertTrue(PC._bump_barred(7, mkpr(), seen))

    def test_cancelled_only_head_gets_a_new_generation_once(self):
        self.runs, seen = CANCELLED, {}
        self.assertEqual(PC._cancelled_only_generation(7, mkpr(), seen), 1)
        self.assertEqual(PC._cancelled_only_generation(7, mkpr(), seen), 1)

    def test_cancelled_only_head_is_dispatched_by_the_cli_path(self):
        self.runs, seen = CANCELLED, {}
        PC.dispatch_ci(7, mkpr(), seen, [], [], PC._cancelled_only_generation(7, mkpr(), seen))
        self.assertIn("ci.yml", self.dispatched())

    def test_started_run_keeps_generation_zero(self):
        live = {"id": 2, "path": ".github/workflows/ci.yml", "status": "in_progress", "conclusion": None}
        self.runs = CANCELLED + [live]
        self.assertEqual(PC._cancelled_only_generation(7, mkpr(), {}), 0)


if __name__ == "__main__":
    unittest.main()
