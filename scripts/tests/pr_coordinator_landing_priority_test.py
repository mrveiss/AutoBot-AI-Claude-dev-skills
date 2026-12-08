"""Landing priority of scripts/pr-coordinator (owner 2026-12-09: "the pr that is next in line for landing gets all the
compute of runners"). Landing run first, pre-flights fill the rest; pre-flight stays uncapped and nothing is dropped."""
import importlib.machinery, importlib.util, json, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_lp", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_lp", loader))
loader.exec_module(PC)

SHA = {7: "a" * 40, 8: "b" * 40, 9: "c" * 40}


def run(rid, status, n=None, branch="x", event="workflow_dispatch"):
    title = f"PR #{n} @ {SHA[n][:9]}" if n else "CI"
    return {"databaseId": rid, "status": status, "event": event, "headBranch": branch, "displayTitle": title}


def pr(n, land_next=False):
    return {"number": n, "headRefOid": SHA[n], "labels": {"nodes": [{"name": "land-next"}] if land_next else []}}


SEEN = {f"{n}:preflight:{SHA[n]}": 1 for n in (7, 8)}   # 7 and 8 were dispatched at the pre-flight tier; 9 was not
PRS = [pr(7), pr(8), pr(9, land_next=True)]


class Landing(unittest.TestCase):
    def setUp(self):
        PC.TICK.clear()
        PC.RECENT.clear()
        self.log = []

    def tick(self, runs, prs=PRS):
        PC.TICK["ci_runs"] = runs
        with mock.patch.object(PC, "cancel") as cancel, mock.patch.object(PC, "PREFLIGHT", True):
            PC.landing_priority_phase(prs, dict(SEEN), self.log)
        return cancel

    def test_stack_run_active_yields_only_queued_preflights(self):
        runs = [run(1, "in_progress", branch="stack/s1"), run(2, "queued", 7), run(3, "in_progress", 8),
                run(4, "queued", 9), run(5, "queued", branch="main", event="push")]
        cancel = self.tick(runs)
        self.assertTrue(PC.TICK["landing"])
        self.assertEqual([c.args[0] for c in cancel.call_args_list], ["2"])
        self.assertEqual(cancel.call_args.args[3], "yield to landing run (owner 2026-12-09)")
        self.assertIn("landing priority", self.log[0])

    def test_land_next_full_run_is_a_landing_run_and_is_never_cancelled(self):
        cancel = self.tick([run(4, "queued", 9), run(2, "queued", 7)])
        self.assertTrue(PC.TICK["landing"])
        self.assertEqual([c.args[0] for c in cancel.call_args_list], ["2"])

    def test_no_landing_run_is_uncapped_and_cancels_nothing(self):
        cancel = self.tick([run(2, "queued", 7), run(3, "queued", 8), run(6, "completed", branch="stack/s0")])
        self.assertFalse(PC.TICK["landing"])
        cancel.assert_not_called()
        self.assertEqual(self.log, [])
        self.assertEqual(PC.PREFLIGHT_WIDTH, PC.sys.maxsize)

    def test_in_progress_preflight_is_never_cancelled(self):
        cancel = self.tick([run(1, "queued", branch="stack/s1"), run(3, "in_progress", 8)])
        cancel.assert_not_called()

    def test_ci_runs_is_one_gh_call_per_tick(self):
        listed = json.dumps([run(1, "queued", branch="stack/s")])
        with mock.patch.object(PC, "sh_rc", return_value=(0, listed, "")) as sh:
            PC.landing_run_active(PRS, SEEN)
            PC.ci_runs()
            PC.landing_run_active(PRS, SEEN)
        self.assertEqual(sh.call_count, 1)


class Redispatch(unittest.TestCase):
    def setUp(self):
        PC.TICK.clear()

    def test_dispatch_is_deferred_while_landing_and_goes_when_it_ends(self):
        p = {"number": 7, "headRefOid": SHA[7]}
        args = (p, "ci.yml", "br", "k", "base", "", {}, [], [])
        with mock.patch.object(PC, "PREFLIGHT", True), mock.patch.object(PC, "tier_declared", return_value=True), \
                mock.patch.object(PC, "sh_rc", return_value=(0, "{}", "")) as post:
            PC.TICK["landing"] = True
            self.assertEqual(PC.dispatch_workflow(7, *args), "deferred")
            post.assert_not_called()
            PC.TICK["landing"] = False                      # the landing run ended: a later tick dispatches
            self.assertEqual(PC.dispatch_workflow(7, *args), "ok")
            self.assertIn("inputs[tier]=preflight", post.call_args.args)

    def test_yielded_run_is_not_rerun_during_landing_and_is_rerun_after(self):
        """The tick's cancelled-run rerun (gh run rerun) is the re-dispatch path for the yielded pre-flight."""
        p, log = {"number": 7, "headRefOid": SHA[7]}, []
        with mock.patch.object(PC, "PREFLIGHT", True), mock.patch.object(PC, "DRY", False), \
                mock.patch.object(PC, "sh") as sh:
            PC.TICK["landing"] = True
            self.assertFalse(PC._rerun_cancelled(7, p, ["2"], False, False, dict(SEEN), log))
            sh.assert_not_called()
            PC.TICK["landing"] = False
            self.assertTrue(PC._rerun_cancelled(7, p, ["2"], False, False, dict(SEEN), log))
            sh.assert_called_once_with("gh", "run", "rerun", "2", "--repo", PC.REPO)


if __name__ == "__main__":
    unittest.main()
