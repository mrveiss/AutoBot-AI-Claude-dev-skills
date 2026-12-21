"""ci-priority (dev-skills #90): never cancel release/main runs or non-pull_request runs; cancel only non-slot PR-branch runs."""
import stat, subprocess, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "ci-priority"
RUNS = [  # id, branch, event
    (1, "release", "push"), (2, "main", "push"), (3, "issue-9-other", "pull_request"),
    (4, "issue-7-next", "pull_request"), (5, "issue-8-slot", "pull_request"),
    (6, "release", "release"), (7, "main", "schedule"), (8, "main", "pull_request"),
    (9, "issue-9-other", "push"), (10, "issue-9-other", "workflow_dispatch"),
    (11, "main", "workflow_dispatch"), (12, "release", "workflow_dispatch"),
    (13, "issue-8-slot", "workflow_dispatch"),
]


def stub(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class CiPriority(unittest.TestCase):
    def run_priority(self, ledger='echo "ci-slot:8 x"\n', holder_lookup_ok=True):
        """Returns (exit code, cancelled run ids)."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        s = tmp / ".claude" / "scripts"
        s.mkdir(parents=True), (tmp / "bin").mkdir()
        log = tmp / "cancel.log"
        listing = "".join(f"{i} {b} {e}\\n" for i, b, e in RUNS)
        stub(tmp / "bin" / "gh", f'''case "$*" in
  "run list"*) printf "{listing}";;
  "pr list"*) echo '[{{"number":93,"headRefName":"issue-9-other"}}]';;
  "pr view 7"*) echo issue-7-next;;
  "pr view 8"*) {'echo issue-8-slot;;' if holder_lookup_ok else 'exit 1;;'}
esac
''')
        stub(s / "ledger", ledger)
        stub(s / "ci-cancel", f'echo "$*" >> {log}\n')
        r = subprocess.run(["bash", str(SCRIPT), "7"], env={"HOME": str(tmp), "PATH": f"{tmp}/bin:/usr/bin:/bin"},
                           capture_output=True, text=True)
        self.calls = log.read_text().splitlines() if log.exists() else []
        return r.returncode, [c.split()[0] for c in self.calls]

    def cancelled(self):
        rc, ids = self.run_priority()
        self.assertEqual(rc, 0)
        return ids

    def test_only_non_slot_pr_branch_run_cancelled(self):
        # release push (1), release event (6), main push/schedule/PR (2,7,8), non-PR push (9) are kept;
        # the kept PR (4) and the slot PR (5) too; only 3 (pull_request) and 10 (workflow_dispatch) on the non-slot PR branch are cancelled; 11/12 main/release dispatch and 13 slot dispatch are kept.
        self.assertEqual(sorted(self.cancelled(), key=int), ["3", "10"])

    def test_cancel_gets_branch_pr_and_event_so_it_needs_no_lookup(self):
        self.cancelled()
        by_id = {c.split()[0]: c for c in self.calls}
        self.assertTrue(by_id["3"].endswith("issue-9-other 93 pull_request"), by_id["3"])
        self.assertTrue(by_id["10"].endswith("issue-9-other 93 workflow_dispatch"), by_id["10"])

    def test_unreadable_ledger_cancels_nothing(self):
        rc, ids = self.run_priority(ledger="exit 1\n")    # #18589: an incomplete kept list must never cancel
        self.assertEqual((rc, ids), (2, []))

    def test_failed_slot_holder_lookup_cancels_nothing(self):
        rc, ids = self.run_priority(holder_lookup_ok=False)
        self.assertEqual((rc, ids), (2, []))


if __name__ == "__main__":
    unittest.main()
