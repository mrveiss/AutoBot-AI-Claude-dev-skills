"""Landing priority of scripts/pr-coordinator (owner 2026-12-09): runner compute goes 1 the run that is landing,
2 the next PR to land, 3 every other pre-flight. Routing, not a limit: pre-flight stays uncapped, nothing is dropped."""
import importlib.machinery, importlib.util, json, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_lp", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_lp", loader))
loader.exec_module(PC)
PC.PER_PR_CI = True   # these tests drive the per-PR CI paths: switch on (owner 2026-12-09 default is off)

SHA = {n: f"{n:x}" * 40 for n in range(1, 10)}


def run(rid, status, n=None, branch="x", event="workflow_dispatch"):
    title = f"PR #{n} @ {SHA[n][:9]}" if n else "CI"
    return {"databaseId": rid, "status": status, "event": event, "headBranch": branch, "displayTitle": title}


def pr(n, land_next=False):
    return {"number": n, "headRefOid": SHA[n], "labels": {"nodes": [{"name": "land-next"}] if land_next else []}}


# #1 is landing (land-next, full run), #2 is next to land (land-next), #7 and #8 are other PRs; 2, 7, 8 hold pre-flights
SEEN = {f"{n}:preflight:{SHA[n]}": 1 for n in (2, 7, 8)}
PRS = [pr(1, True), pr(2, True), pr(7), pr(8)]
STACK_PRS = [pr(1), pr(2, True), pr(7), pr(8)]   # a stack run is landing: #1 is already in it, #2 is next
STACK = run(90, "in_progress", branch="stack/s1")
LANDING_FULL = run(91, "in_progress", 1)


class Tiers(unittest.TestCase):
    def setUp(self):
        PC.TICK.clear()
        PC.RECENT.clear()
        self.log = []

    def tick(self, runs, prs=PRS):
        PC.TICK["ci_runs"] = runs
        with mock.patch.object(PC, "cancel") as cancel, mock.patch.object(PC, "PREFLIGHT", True):
            PC.landing_priority_phase(prs, dict(SEEN), self.log)
        return cancel

    def test_tier_order_landing_next_other(self):
        PC.TICK["ci_runs"] = [LANDING_FULL]
        self.assertEqual([PC.landing_priority(n, PRS, SEEN) for n in (1, 2, 7, 8)], [1, 2, 3, 3])

    def test_tier1_present_tier3_yields_tier2_neither_yielded_nor_held(self):
        cancel = self.tick([STACK, run(3, "queued", 7), run(4, "queued", 2), run(5, "in_progress", 8)], STACK_PRS)
        self.assertEqual([c.args[0] for c in cancel.call_args_list], ["3"])          # only the queued tier-3 run
        self.assertEqual(cancel.call_args.args[3], "yield to landing run (owner 2026-12-09)")
        self.assertIn("landing run first, pre-flights fill the rest", self.log[0])
        self.assertTrue(PC.yields_to_priority(7))
        self.assertFalse(PC.yields_to_priority(2))                                   # tier 2 dispatches beside tier 1

    def test_landing_pr_full_run_and_tier2_run_keep_tier3_yielding(self):
        cancel = self.tick([LANDING_FULL, run(3, "queued", 7), run(4, "queued", 1)])
        self.assertEqual([c.args[0] for c in cancel.call_args_list], ["3"])          # the landing PR's own run stays
        PC.TICK.clear()
        cancel = self.tick([run(4, "in_progress", 2), run(3, "queued", 7)], STACK_PRS)   # tier-2 pre-flight only
        self.assertEqual([c.args[0] for c in cancel.call_args_list], ["3"])

    def test_no_tier1_or_tier2_run_tier3_runs_normally(self):
        cancel = self.tick([run(3, "queued", 7), run(5, "queued", 8), run(6, "completed", branch="stack/s0")])
        cancel.assert_not_called()
        self.assertFalse(PC.yields_to_priority(7))
        self.assertEqual(self.log, [])
        self.assertEqual(PC.PREFLIGHT_WIDTH, PC.sys.maxsize)

    def test_in_progress_tier3_preflight_is_never_cancelled(self):
        self.tick([STACK, run(5, "in_progress", 8)], STACK_PRS).assert_not_called()

    def test_ci_runs_is_one_gh_call_per_tick(self):
        listed = json.dumps([STACK])
        with mock.patch.object(PC, "sh_rc", return_value=(0, listed, "")) as sh:
            PC.priority_runs_active(PRS, SEEN)
            PC.ci_runs()
            PC.landing_run_active(PRS, SEEN)
        self.assertEqual(sh.call_count, 1)


class Redispatch(unittest.TestCase):
    def setUp(self):
        PC.TICK.clear()
        gate = mock.patch.object(PC, "dispatch_gate", return_value="")   # gate: behind_gate_test
        gate.start()
        self.addCleanup(gate.stop)

    def test_tier3_dispatch_deferred_then_goes_tier2_always_goes(self):
        args = ("ci.yml", "br", "k", "base", "", {}, [], [])
        with mock.patch.object(PC, "PREFLIGHT", True), mock.patch.object(PC, "tier_declared", return_value=True), \
                mock.patch.object(PC, "sh_rc", return_value=(0, "{}", "")) as post:
            PC.TICK.update({"landing": True, "tiers": {7: 3, 2: 2}})
            self.assertEqual(PC.dispatch_workflow(7, {"number": 7, "headRefOid": SHA[7]}, *args), "deferred")
            post.assert_not_called()
            self.assertEqual(PC.dispatch_workflow(2, {"number": 2, "headRefOid": SHA[2]}, *args), "ok")
            PC.TICK["landing"] = False                      # tier 1/2 runs finished: the next tick dispatches tier 3
            self.assertEqual(PC.dispatch_workflow(7, {"number": 7, "headRefOid": SHA[7]}, *args), "ok")
            self.assertIn("inputs[tier]=preflight", post.call_args.args)

    def test_yielded_run_is_rerun_the_tick_no_priority_run_is_active(self):
        p = {"number": 7, "headRefOid": SHA[7]}
        with mock.patch.object(PC, "PREFLIGHT", True), mock.patch.object(PC, "DRY", False), \
                mock.patch.object(PC, "sh") as sh:
            PC.TICK.update({"landing": True, "tiers": {7: 3}})
            self.assertFalse(PC._rerun_cancelled(7, p, ["3"], False, False, dict(SEEN), []))
            sh.assert_not_called()
            PC.TICK["landing"] = False
            self.assertTrue(PC._rerun_cancelled(7, p, ["3"], False, False, dict(SEEN), []))
            sh.assert_called_once_with("gh", "run", "rerun", "3", "--repo", PC.REPO)


if __name__ == "__main__":
    unittest.main()
