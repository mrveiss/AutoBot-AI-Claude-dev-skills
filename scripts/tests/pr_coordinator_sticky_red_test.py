"""pr-coordinator #61: the `<n>:red:<head>` page memory never parks a PR whose red is gone; GitHub 5xx and container
networking faults classify as infrastructure (re-run, not paged)."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_sticky", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_sticky", loader))
loader.exec_module(PC)
HEAD = "a" * 40


class StickyRed(unittest.TestCase):
    p = {"number": 7, "headRefOid": HEAD}

    def test_cleared_red_at_the_same_head_is_eligible_again_and_the_mark_dropped(self):
        seen = {f"7:red:{HEAD}": 1, "7:red:other": 1}
        self.assertEqual(PC._red_why(self.p, [], False, seen), "")
        self.assertEqual(seen, {"7:red:other": 1})

    def test_a_failing_required_check_still_excludes_and_keeps_the_mark(self):
        seen = {f"7:red:{HEAD}": 1}
        self.assertEqual(PC._red_why(self.p, ["python-suite"], False, seen), "red")
        self.assertIn(f"7:red:{HEAD}", seen)

    def test_a_new_red_at_the_same_head_pages_again(self):
        seen, att = {f"7:red:{HEAD}": 1}, []
        PC._red_why(self.p, [], False, seen)
        pr = {**self.p, "owner": "o", "alive": "a", "headRefName": "b", "title": "t"}
        PC._pr_page(pr, seen, att, "red", HEAD, checks=["x"])
        self.assertEqual(len(att), 1)


class InfraClassification(unittest.TestCase):
    def test_runner_faults_are_infra(self):
        for tail in ("##[error]Server Error", "##[error]Internal Server Error",
                     "##[error]Failed request: HTTP 502",
                     "docker: Error response from daemon: failed to set up container networking: x",
                     "Cannot connect to the Docker daemon at unix:///var/run/docker.sock"):
            self.assertTrue(PC.is_infra_failure(tail), tail)

    def test_a_server_error_in_a_failing_test_is_code(self):
        self.assertFalse(PC.is_infra_failure("##[error]Server Error\nFAILED tests/a.py::t - assert 1\n1 failed in 1s"))


if __name__ == "__main__":
    unittest.main()
