"""Dispatch pacing of scripts/pr-coordinator (#22968, owner 2026-12-09): pacing, not a limit. At most
PR_COORDINATOR_DISPATCH_BUDGET new dispatches per tick; the rest are deferred in landing order with no dispatch key."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_pacing", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_pacing", loader))
loader.exec_module(PC)


def sha(n):
    return f"{n:040x}"


def go(n, seen, paced=True):
    p = {"number": n, "headRefOid": sha(n)}
    return PC.dispatch_workflow(n, p, "ci.yml", "br", f"{n}:key", "base", "", seen, [], [], paced=paced)


class Pacing(unittest.TestCase):
    def setUp(self):
        PC.TICK.clear()
        self.addCleanup(PC.TICK.clear)
        self.post = mock.patch.object(PC, "sh_rc", return_value=(0, "{}", "")).start()
        mock.patch.object(PC, "DRY", False).start()
        mock.patch.object(PC, "dispatch_gate", return_value="").start()   # gate: behind_gate_test
        mock.patch.object(PC, "tier_declared", return_value=False).start()
        self.addCleanup(mock.patch.stopall)

    def open_tick(self, budget=20, tiers=None):
        mock.patch.object(PC, "DISPATCH_BUDGET", budget).start()
        PC.TICK["pace"] = {"left": budget, "used": 0, "deferred": set()}
        PC.TICK["tiers"] = tiers or {}

    def test_30_tier3_prs_budget_20_dispatch_20_rest_next_tick_in_order(self):
        self.open_tick(20)
        seen = {}
        results = [go(n, seen) for n in range(1, 31)]
        self.assertEqual(results, ["ok"] * 20 + ["deferred"] * 10)
        self.assertEqual(self.post.call_count, 20)
        self.assertEqual(sorted(PC.TICK["pace"]["deferred"]), list(range(21, 31)))
        self.post.reset_mock()
        self.open_tick(20)                                  # next tick: the deferred ten go, in order
        self.assertEqual([go(n, seen) for n in range(21, 31)], ["ok"] * 10)
        self.assertEqual(self.post.call_count, 10)

    def test_tier1_and_tier2_dispatch_with_budget_at_zero(self):
        self.open_tick(0, {1: 1, 2: 2, 7: 3})
        seen = {}
        self.assertEqual([go(1, seen), go(2, seen), go(7, seen)], ["ok", "ok", "deferred"])
        self.assertEqual(self.post.call_count, 2)

    def test_unpaced_callers_never_wait_on_the_budget(self):
        self.open_tick(0)                                   # findings gate / release checks pass paced=False
        self.assertEqual(go(7, {}, paced=False), "ok")
        self.assertEqual(PC.TICK["pace"]["used"], 1)

    def test_deferral_writes_no_dispatch_key(self):
        self.open_tick(0)
        seen = {}
        self.assertEqual(go(7, seen), "deferred")
        self.assertEqual(seen, {})
        self.post.assert_not_called()

    def test_reruns_draw_from_the_same_budget(self):
        self.open_tick(2)
        with mock.patch.object(PC, "yields_to_priority", return_value=False), mock.patch.object(PC, "sh") as sh:
            self.assertTrue(PC._rerun_cancelled(7, {}, ["a", "b", "c"], False, False, {}, []))
            self.assertEqual(sh.call_count, 2)
            sh.reset_mock()
            self.assertTrue(PC._rerun_cancelled(8, {}, ["d"], False, False, {}, []))
            sh.assert_not_called()
        self.assertEqual(PC.TICK["pace"]["deferred"], {7, 8})   # 7: third run, 8: its only run

    def test_update_branch_draws_from_the_budget(self):
        self.open_tick(0)
        with mock.patch.object(PC, "sh") as sh:
            PC._sync_head(7, {"headRefOid": sha(7)}, [], [], {})
        sh.assert_not_called()

    def test_tick_line(self):
        self.open_tick(20)
        seen = {}
        for n in range(1, 4):
            go(n, seen)
        PC.TICK["pace"]["deferred"] |= {8, 9}
        want = "dispatch pacing: 3 dispatched, 2 PRs deferred to the next tick (budget 20, #22968)"
        self.assertEqual(PC.pace_line(), want)

    def test_default_budget_is_20(self):
        self.assertEqual(PC.DISPATCH_BUDGET, 20)

    def test_rate_snapshot_opens_the_budget(self):
        with mock.patch.object(PC, "sh", return_value=""):
            PC.rate_snapshot([])
        self.assertEqual(PC.TICK["pace"], {"left": PC.DISPATCH_BUDGET, "used": 0, "deferred": set()})


if __name__ == "__main__":
    unittest.main()
