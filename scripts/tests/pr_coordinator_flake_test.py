"""flake_rerun of scripts/pr-coordinator (#98): shard-only red outside the PR's tests is re-run once per head."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")


def load():
    loader = importlib.machinery.SourceFileLoader("pr_coordinator", PATH)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator", loader))
    loader.exec_module(mod)
    return mod


PC = load()
SHARD = "python-suite (shard 3/8)"
FAIL = "FAILED tests/x_test.py::test_flaky - assert 0\n1 failed, 9 passed"


class FlakeRerun(unittest.TestCase):
    def setUp(self):
        self.calls, self.files, self.path = [], "src/a.py\ntests/a_test.py", "/.github/workflows/ci.yml"
        self.tail = FAIL
        PC.log_tail = lambda job: self.tail
        PC.proof_status = lambda p, seen: None
        PC.sh = self.fake_sh
        PC.DRY = False
        self.log, self.seen, self.att = [], {}, []

    def fake_sh(self, *a, **k):
        self.calls.append(a)
        if a[:3] == ("gh", "api", f"repos/{PC.REPO}/pulls/9/files"):
            return self.files
        return self.path if a[-1] == ".path" else "555"

    def pr(self, red):
        return {"number": 9, "headRefOid": "abcdef0123", "title": "t", "red": red,
                "red_ids": {c: 11 for c in red}}

    def reruns(self):
        return [c for c in self.calls if c[:3] == ("gh", "run", "rerun")]

    def test_reruns_once_and_raises_flake(self):
        p = self.pr([SHARD])
        self.assertEqual(PC.flake_rerun(p, self.seen, self.log, self.att), [])
        self.assertEqual(self.reruns(), [("gh", "run", "rerun", "555", "--failed", "--repo", PC.REPO)])
        self.assertEqual(self.att[0]["kind"], "flake")
        self.assertEqual(self.att[0]["tests"], ["tests/x_test.py::test_flaky"])
        self.assertEqual(PC.flake_rerun(p, self.seen, self.log, self.att), [SHARD])   # same head: red, no second rerun
        self.assertEqual(len(self.reruns()), 1)

    def test_non_shard_red_is_untouched(self):
        self.assertEqual(PC.flake_rerun(self.pr([SHARD, "lint"]), self.seen, self.log, self.att), [SHARD, "lint"])
        self.assertEqual(self.reruns(), [])

    def test_failure_in_a_test_the_pr_touches_is_red(self):
        self.files = "tests/x_test.py"
        self.assertEqual(PC.flake_rerun(self.pr([SHARD]), self.seen, self.log, self.att), [SHARD])
        self.assertEqual(self.reruns(), [])

    def test_no_failed_line_is_red(self):
        self.tail = "Process completed with exit code 1."
        self.assertEqual(PC.flake_rerun(self.pr([SHARD]), self.seen, self.log, self.att), [SHARD])

    def test_other_workflow_is_red(self):
        self.path = ".github/workflows/other.yml"
        self.assertEqual(PC.flake_rerun(self.pr([SHARD]), self.seen, self.log, self.att), [SHARD])
        self.assertEqual(self.reruns(), [])


if __name__ == "__main__":
    unittest.main()
