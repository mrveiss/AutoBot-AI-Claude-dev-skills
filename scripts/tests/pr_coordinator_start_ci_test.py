"""dispatch_ci is the one start path (the sync workflow takes no start input); legacy callers only page;
`--dispatch` on a cancelled-only head opens a new generation (dev-skills #100)."""
import os
import unittest

from pr_coordinator_dispatch_test import BASE, HEAD, PC, Base, mkpr

CANCELLED = [{"id": 1, "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "cancelled"}]


class LegacyStartPaths(Base):
    """start_suite_dispatch is gone: dispatch_ci is the one path; the legacy callers only page."""
    def skip_ci(self):
        PC.sh = lambda *a, **k: ("[skip ci] x" if "/commits/" in " ".join(a) else self.sh(*a, **k))

    def test_dispatchable_skip_ci_head_is_started_by_dispatch_ci(self):
        self.assertTrue(PC.dispatch_ci(7, mkpr(), {}, [], []))
        self.assertEqual(self.dispatched(), list(PC.SUITE_WORKFLOWS) + [w for w in PC.META_WORKFLOWS])
        self.assertFalse(hasattr(PC, "start_suite_dispatch"))

    def test_skip_ci_head_after_dispatch_declined_pages_once_posts_nothing(self):
        self.skip_ci()
        os.environ["PR_COORDINATOR_DISPATCH"] = "0"
        seen, att = {}, []
        self.assertFalse(PC.dispatch_ci(7, mkpr(), seen, [], att))
        for _ in range(2):
            PC.start_ci_or_report(7, {**mkpr(), "total": 1}, "#7 " + HEAD[:9] + " WAIT", seen, [], att)
        self.assertEqual(self.posts, [])
        self.assertEqual([a["kind"] for a in att], ["no-ci"])
        self.assertFalse([c for c in self.calls if "sync-branches-with-main.yml" in " ".join(c)])

    def test_recheck_legacy_pages_once_and_posts_nothing(self):
        PC.RECHECK["7"] = HEAD[:9]
        self.addCleanup(PC.RECHECK.pop, "7", None)
        seen, att = {}, []
        for _ in range(2):
            PC._recheck_step(7, mkpr(), ["1\tcompleted\tfailure"], False, seen, [], False, att)
        self.assertEqual(self.posts, [])
        self.assertEqual([a["kind"] for a in att], ["no-ci"])

    def test_kill_switch_starts_nothing(self):
        os.environ["PR_COORDINATOR_DISPATCH"] = "0"
        self.assertFalse(PC.dispatch_ci(7, mkpr(), {}, [], []))
        self.assertEqual(self.posts, [])

    def test_unreadable_merge_base_posts_nothing(self):
        self.base = ""
        self.assertTrue(PC.dispatch_ci(7, mkpr(), {}, [], []))
        self.assertEqual(self.posts, [])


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
        self.assertTrue(PC._bump_barred(7, mkpr(mergeStateStatus="UNKNOWN"), seen))
        self.assertTrue(PC._bump_barred(7, mkpr(mergeable="CONFLICTING"), seen))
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
