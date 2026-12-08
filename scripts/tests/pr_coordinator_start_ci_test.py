"""Start-CI paths use the canonical ci.yml dispatch, never the sync workflow's removed start input; `--dispatch` on a
cancelled-only head opens a new generation (dev-skills #100)."""
import unittest

from pr_coordinator_dispatch_test import BASE, HEAD, PC, Base, mkpr

CANCELLED = [{"id": 1, "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "cancelled"}]


class StartSuiteDispatch(Base):
    def test_start_suite_posts_ci_yml_with_canonical_inputs(self):
        seen, log = {}, []
        PC.start_suite_dispatch(7, mkpr(), seen, log, [])
        inputs = {"inputs[pr_number]": "7", "inputs[head_sha]": HEAD, "inputs[base_sha]": BASE}
        self.assertEqual(self.posts, [("ci.yml", "issue-7-x", inputs)])
        self.assertTrue(any(isinstance(v, dict) for v in seen.values()))

    def test_unreadable_merge_base_dispatches_nothing(self):
        self.base, log = "", []
        PC.start_suite_dispatch(7, mkpr(), {}, log, [])
        self.assertEqual(self.posts, [])
        self.assertTrue(any("merge base unreadable" in l for l in log))

    def test_skip_ci_head_start_uses_dispatch_not_the_sync_workflow(self):
        PC.sh = lambda *a, **k: ("[skip ci] x" if "/commits/" in " ".join(a) else self.sh(*a, **k))
        PC.start_ci_or_report(7, {**mkpr(), "total": 1}, "#7 " + HEAD[:9] + " WAIT", {}, [], [])
        self.assertEqual(self.dispatched(), ["ci.yml"])
        self.assertFalse([c for c in self.calls if "sync-branches-with-main.yml" in " ".join(c)])

    def test_recheck_start_uses_dispatch_not_the_sync_workflow(self):
        PC.RECHECK[str(7)] = HEAD[:9]
        self.addCleanup(PC.RECHECK.pop, "7", None)
        PC._recheck_step(7, mkpr(), ["1\tcompleted\tfailure"], False, {}, [])
        self.assertEqual(self.dispatched(), ["ci.yml"])


class CancelledOnlyHead(Base):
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
