"""pr-coordinator #61: the `<n>:red:<head>` page memory never parks a PR whose red is gone; GitHub 5xx and container
networking faults classify as infrastructure (re-run, not paged)."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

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
        for tail in ("##[error]Server Error",
                     "docker: Error response from daemon: failed to set up container networking: x",
                     "Cannot connect to the Docker daemon at unix:///var/run/docker.sock"):
            self.assertTrue(PC.is_infra_failure(tail), tail)

    def test_an_app_http_500_is_not_infra(self):
        for tail in ("curl: (22) The requested URL returned error: 500\n##[error]Process completed with exit code 22.",
                     "##[error]Internal Server Error", "##[error]smoke check got HTTP 502 from /api/health"):
            self.assertFalse(PC.is_infra_failure(tail), tail)

    def test_a_server_error_in_a_failing_test_is_code(self):
        self.assertFalse(PC.is_infra_failure("##[error]Server Error\nFAILED tests/a.py::t - assert 1\n1 failed in 1s"))


class InfraRerun(unittest.TestCase):
    """#61 AC3: a red whose log tail is an infra fault is re-run once and reports no red (so it is not paged)."""
    def setUp(self):
        PC._FACTS.update(d={}, dirty=False)           # the infra verdict is a persisted fact keyed by job id

    def run_infra(self, tail, proof=""):
        p = {"number": 7, "headRefOid": HEAD, "red": ["smoke"], "red_ids": {"smoke": 55}}
        calls, seen, log = [], {}, []
        fake_sh = lambda *a, **k: calls.append(a) or "900"
        with mock.patch.object(PC, "sh_rc", return_value=(0, tail, "")), mock.patch.object(PC, "sh", fake_sh), \
                mock.patch.object(PC, "proof_status", return_value=proof), mock.patch.object(PC, "DRY", False):
            return PC.infra_rerun(p, seen, log), calls, seen

    def test_infra_red_is_rerun_not_paged(self):
        red, calls, seen = self.run_infra("##[error]Server Error")
        self.assertEqual(red, [])
        self.assertTrue(any(c[:3] == ("gh", "run", "rerun") and c[3] == "900" for c in calls))
        self.assertIn(f"7:infra-rerun:{HEAD}:smoke", seen)

    def test_code_red_is_returned_and_not_rerun(self):
        red, calls, _ = self.run_infra("FAILED tests/a.py::t - assert 1\n1 failed in 1s")
        self.assertEqual(red, ["smoke"])
        self.assertFalse(any(c[:3] == ("gh", "run", "rerun") for c in calls))


if __name__ == "__main__":
    unittest.main()
