"""pr-coordinator #85: after the cutover every active pull_request-event run is cancelled (slot branches too, slot runs
are workflow_dispatch), the unpark phase is paced, and --sweep-pr-events runs without the pass lock."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_pr_event", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_pr_event", loader))
loader.exec_module(PC)
REPO = PC.REPO
SLOT_SHA = "a" * 40


def pr(n, branch, sha=SLOT_SHA, parked=False):
    return {"number": n, "headRefName": branch, "headRefOid": sha, "headRepository": {"nameWithOwner": REPO},
            "isDraft": parked, "labels": {"nodes": [{"name": PC.PARK_LABEL}] if parked else []}}


class Sweep(unittest.TestCase):
    def setUp(self):
        self.cancelled = []
        PC.RECENT.clear()
        for patch in (mock.patch.object(PC, "DRY", False), mock.patch.object(PC.time, "sleep"),
                      mock.patch.object(PC, "sh", lambda *a, **k: self.cancelled.append(a) or "")):
            patch.start()
            self.addCleanup(patch.stop)

    def test_every_pull_request_run_is_cancelled_including_on_slot_branches(self):
        prs = [pr(1, "issue-1"), pr(2, "issue-2", "b" * 40)]
        runs = [["10", "issue-1", SLOT_SHA, "pull_request", REPO],            # a slot branch's pull_request run
                ["11", "issue-2", "b" * 40, "pull_request", REPO],
                ["12", "issue-1", SLOT_SHA, "workflow_dispatch", REPO],       # the slot's own dispatched run stays
                ["13", "main", "c" * 40, "pull_request", REPO],               # protected: never touched
                ["14", "issue-1", SLOT_SHA, "push", REPO]]
        log = []
        PC.pr_event_sweep(runs, prs, log)
        self.assertEqual([c[1] for c in self.cancelled], ["10", "11"])
        self.assertEqual([c[-3:] for c in self.cancelled],
                         [("issue-1", "1", "pull_request"), ("issue-2", "2", "pull_request")])
        self.assertEqual(len(log), 2)

    def test_run_without_a_unique_pr_is_cancelled_with_no_pr_number(self):
        PC.pr_event_sweep([["20", "gone", SLOT_SHA, "pull_request", REPO]], [], [])
        self.assertEqual(self.cancelled[0][-2], "-")

    def test_cli_before_the_cutover_does_nothing(self):
        with mock.patch.object(PC, "cutover_done", return_value=False), mock.patch.object(PC, "actions_runs") as runs:
            self.assertEqual(PC.run_cli(["--sweep-pr-events"]), 0)
        runs.assert_not_called()

    def test_cli_sweeps_without_taking_the_pass_lock(self):
        runs = [["30", "issue-1", SLOT_SHA, "pull_request", REPO]]
        with mock.patch.object(PC, "cutover_done", return_value=True), \
                mock.patch.object(PC, "actions_runs", return_value=runs), \
                mock.patch.object(PC, "rest_open_prs", return_value=[pr(1, "issue-1")]), \
                mock.patch.object(PC, "take_pass_lock") as lock, mock.patch.object(PC, "save_recent") as save, \
                mock.patch.object(PC, "load_recent"):
            self.assertEqual(PC.run_cli(["--sweep-pr-events"]), 0)
        lock.assert_not_called()
        save.assert_called_once_with()   # merge-on-write, never a plain overwrite
        self.assertEqual(self.cancelled[0][1], "30")


class UnparkPacing(unittest.TestCase):
    def test_after_cutover_at_most_n_are_unparked_per_pass_and_slots_are_exempt(self):
        prs = [pr(n, f"issue-{n}", parked=True) for n in range(1, 6)]
        done, log = [], []
        with mock.patch.object(PC, "cutover_state", return_value=True), mock.patch.object(PC, "DRY", False), \
                mock.patch.object(PC, "UNPARK_PER_PASS", 2), \
                mock.patch.object(PC, "is_release_promotion", return_value=False), \
                mock.patch.object(PC, "_unpark", lambda n, p, log, att: done.append(n) or True):
            PC.unpark_phase(prs, [5], log)
        self.assertEqual(done, [1, 2, 5])
        self.assertEqual(sum("deferred" in line for line in log), 2)


if __name__ == "__main__":
    unittest.main()
