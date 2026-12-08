"""rate_snapshot of scripts/pr-coordinator (#90): one `gh api rate_limit` call, logged; under RATE_LOW the tick is DEGRADED."""
import importlib.machinery, importlib.util, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")


def load():
    loader = importlib.machinery.SourceFileLoader("pr_coordinator_rate", PATH)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_rate", loader))
    loader.exec_module(mod)
    return mod


PC = load()


class RateSnapshot(unittest.TestCase):
    def snap(self, answer):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, tmp)
        log = []
        with mock.patch.object(PC, "STATE", tmp), mock.patch.object(PC, "DRY", False), \
                mock.patch.object(PC, "sh", return_value=answer) as sh:
            line = PC.rate_snapshot(log)
        self.assertEqual(sh.call_count, 1)                    # ONE call per tick
        self.assertEqual(sh.call_args.args[:3], ("gh", "api", "rate_limit"))
        written = (tmp / "rate-limit.log").read_text() if (tmp / "rate-limit.log").exists() else ""
        return line, log, written

    def test_healthy_tick_records_and_stays_normal(self):
        line, log, written = self.snap("4000\t1700000000\t4900\t1700000100")
        self.assertFalse(PC.LOW_QUOTA)
        self.assertIn("core_remaining=4000", written)
        self.assertIn("graphql_reset=1700000100", written)
        self.assertEqual(log, [])

    def test_low_remaining_degrades_and_says_why(self):
        line, log, written = self.snap("120\t1700000000\t4900\t1700000100")
        self.assertTrue(PC.LOW_QUOTA)
        self.assertIn("degraded=1", written)
        self.assertTrue(any("DEGRADED" in x and "120" in x for x in log), log)

    def test_low_graphql_alone_degrades(self):
        line, log, written = self.snap("4000\t1700000000\t120\t1700000100")
        self.assertTrue(PC.LOW_QUOTA)
        self.assertIn("degraded=1", written)
        self.assertTrue(any("DEGRADED" in x and "graphql remaining 120" in x for x in log), log)

    def test_degraded_tick_admits_no_fork_pr(self):
        p = {"number": 7, "headRefName": "f", "headRefOid": "a" * 40, "isDraft": False, "mergeable": "MERGEABLE",
             "changedFiles": 1, "awaiting": False, "isCrossRepository": True, "labels": []}
        r = mock.MagicMock()
        r.hgetall.return_value = {}
        r.exists.return_value = False
        with mock.patch.object(PC, "LOW_QUOTA", True), mock.patch.object(PC, "fork_stuck_behind", return_value=False), \
                mock.patch.object(PC, "proof_status", return_value=None), \
                mock.patch.object(PC, "review_ok", return_value=True):
            self.assertEqual(PC.admission_why(p, r, [], {}, {7}, {}), PC.LOW_FORK_WHY)
            p["isCrossRepository"] = False
            self.assertEqual(PC.admission_why(p, r, [], {}, {7}, {}), "")
        with mock.patch.object(PC, "LOW_QUOTA", False), \
                mock.patch.object(PC, "fork_stuck_behind", return_value=False), \
                mock.patch.object(PC, "proof_status", return_value=None), \
                mock.patch.object(PC, "review_ok", return_value=True):
            p["isCrossRepository"] = True
            self.assertEqual(PC.admission_why(p, r, [], {}, {7}, {}), "")

    def test_unreadable_snapshot_stays_normal_and_logs(self):
        line, log, written = self.snap("")
        self.assertFalse(PC.LOW_QUOTA)
        self.assertIsNone(line)
        self.assertTrue(any("unreadable" in x for x in log), log)

    def test_cancel_passes_event_to_ci_cancel(self):
        with mock.patch.object(PC, "DRY", False), mock.patch.object(PC, "sh") as sh, mock.patch.object(PC.time, "sleep"):
            PC.RECENT.clear()
            PC.cancel("9", "issue-1", 4, "why", [], "pull_request")
        self.assertEqual(sh.call_args.args[-3:], ("issue-1", "4", "pull_request"))


if __name__ == "__main__":
    unittest.main()
