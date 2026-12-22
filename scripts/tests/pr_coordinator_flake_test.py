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
GATE = "python-suite"
FIXTURE = Path(__file__).with_name("fixtures") / "python_suite_shard_failure.log"
REAL = FIXTURE.read_text(encoding="utf-8")        # trimmed from a real failed python-suite shard job log
TEST_FILE = "autobot-backend/plugin_enable_state_test.py"
TEST_NAME = "test_a_disable_on_one_worker_silences_hooks_and_tools_on_the_other_within_the_ttl"
TEST = f"{TEST_FILE}::{TEST_NAME}"


def stamped(text):
    """The Actions API prefixes every line with a timestamp (the first one with a BOM)."""
    return "\n".join(("\ufeff" if i == 0 else "") + "2026-12-08T06:02:31.4373117Z " + x
                     for i, x in enumerate(text.splitlines()))


class ParseFailures(unittest.TestCase):
    def test_real_log_has_no_failed_lines_but_one_failure_block(self):
        self.assertNotIn("\nFAILED ", REAL)
        self.assertEqual(PC.failed_tests(REAL), [("autobot-backend/plugin_enable_state_test.py",
                                                  TEST.split("::")[1])])

    def test_timestamped_log_parses_the_same(self):
        self.assertEqual(PC.failed_tests(PC.clean_log(stamped(REAL), None)), PC.failed_tests(REAL))

    def test_failure_block_beyond_the_last_200_lines_is_still_found(self):
        log = REAL + "\n" + "\n".join(f"line {i}" for i in range(500))
        self.assertIsNone(PC.failed_tests(PC.clean_log(log)))                # the 200-line tail loses it: refused
        self.assertEqual(len(PC.failed_tests(PC.clean_log(log, None))), 1)   # the whole log keeps it

    def test_no_failures_block_is_refused(self):
        self.assertIsNone(PC.failed_tests("Process completed with exit code 1."))   # no summary line: refused

    def test_two_failures_each_take_their_own_first_location(self):
        log = ("=== FAILURES ===\n___ test_a ___\na/x_test.py:3: in test_a\nE boom\n"
               "___ TestK.test_b[1] ___\nb/y_test.py:9: in test_b\nb/z.py:1: in helper\n"
               "=== short test summary info ===\n=== 2 failed, 3 passed in 1.20s ===")
        self.assertEqual(PC.failed_tests(log), [("a/x_test.py", "test_a"), ("b/y_test.py", "TestK.test_b[1]")])

    def test_truncated_log_without_a_summary_line_is_refused(self):
        cut = REAL[:REAL.index("=== short test summary info")]
        self.assertIsNone(PC.summary_failures(cut))
        self.assertIsNone(PC.failed_tests(cut))

    def test_quiet_summary_without_borders_is_parsed(self):
        self.assertEqual(PC.summary_failures("1 failed, 5 passed in 3.21s"), 1)
        self.assertEqual(PC.summary_failures("2 failed, 1 error, 5 passed in 3.21s (0:00:03)"), 3)

    def test_fixture_summary_total_matches_the_parsed_failures(self):
        self.assertEqual(PC.summary_failures(REAL), 1)

    def test_more_failures_in_the_summary_than_parsed_is_refused(self):
        self.assertIsNone(PC.failed_tests(REAL.replace("1 failed,", "2 failed,")))

    def test_errors_count_towards_the_summary_total(self):
        self.assertIsNone(PC.failed_tests(REAL.replace("1 failed,", "1 failed, 1 error,")))
        self.assertEqual(PC.summary_failures(REAL.replace("1 failed,", "3 failed, 2 errors,")), 5)

    def test_a_failure_hidden_outside_the_failures_block_is_refused(self):
        self.assertIsNone(PC.failed_tests(REAL.replace("=== FAILURES ===", "=== SOMETHING ===")))

    def test_flake_rerun_refuses_when_the_counts_differ(self):
        PC._FACTS.update(d={}, dirty=False)
        PC.sh_rc = lambda *a, **k: (0, REAL.replace("1 failed,", "2 failed,"), "")
        self.assertIsNone(PC.untouched_failures({"python-suite shard 1/2": 11}, {"src/a.py"}))


class FlakeRerun(unittest.TestCase):
    def setUp(self):
        self.calls, self.files, self.path = [], "src/a.py\ntests/a_test.py", "/.github/workflows/ci.yml"
        self.files_rc = 0
        PC._FACTS.update(d={}, dirty=False)           # persisted facts must not leak between cases (same job id, new log)
        self.log_text = REAL
        PC.proof_status = lambda p, seen: None
        PC.sh = self.fake_sh
        PC.sh_rc = self.fake_sh_rc
        PC.DRY = False
        self.log, self.seen, self.att = [], {}, []

    def fake_sh_rc(self, *a):
        """gh reads by URL: job log, PR files, the PR's head, a job's run id, a run's workflow path."""
        self.calls.append(a)
        url = next((x for x in a if x.startswith("repos/")), "")
        if url.endswith("/logs"):
            return 0, self.log_text, ""
        if url.endswith("/files"):
            return self.files_rc, self.files if not self.files_rc else "", ""
        if url.endswith("/pulls/9"):
            return 0, "abcdef0123", ""
        return 0, ("555" if "/actions/jobs/" in url else self.path), ""

    def fake_sh(self, *a, **k):
        self.calls.append(a)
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
        self.assertEqual(self.att[0]["tests"], [TEST])
        self.assertEqual(PC.flake_rerun(p, self.seen, self.log, self.att), [SHARD])   # same head: red, no second rerun
        self.assertEqual(len(self.reruns()), 1)

    def test_shard_plus_derived_gate_is_both_cleared(self):
        """Real red set: the shard job AND the derived `python-suite` gate context."""
        red = [GATE, SHARD]
        self.assertEqual(PC.flake_rerun(self.pr(red), self.seen, self.log, self.att), [])
        self.assertEqual(len(self.reruns()), 1)

    def test_gate_alone_or_gate_with_other_red_is_untouched(self):
        for red in ([GATE], [GATE, SHARD, "lint"], [GATE, "lint"]):
            self.assertEqual(PC.flake_rerun(self.pr(red), self.seen, self.log, self.att), red)
        self.assertEqual(self.reruns(), [])

    def test_non_shard_red_is_untouched(self):
        self.assertEqual(PC.flake_rerun(self.pr([SHARD, "lint"]), self.seen, self.log, self.att), [SHARD, "lint"])
        self.assertEqual(self.reruns(), [])

    def test_failure_in_a_test_the_pr_touches_is_red(self):
        self.files = "autobot-backend/plugin_enable_state_test.py"
        self.assertEqual(PC.flake_rerun(self.pr([SHARD]), self.seen, self.log, self.att), [SHARD])
        self.assertEqual(self.reruns(), [])

    def test_unreadable_pr_files_refuse_the_rerun(self):
        self.files_rc = 1
        self.assertIsNone(PC.pr_files(9))
        self.assertEqual(PC.flake_rerun(self.pr([SHARD]), self.seen, self.log, self.att), [SHARD])
        self.assertEqual(self.reruns(), [])

    def test_no_parsable_failure_is_red(self):
        self.log_text = "Process completed with exit code 1."
        self.assertEqual(PC.flake_rerun(self.pr([SHARD]), self.seen, self.log, self.att), [SHARD])

    def test_other_workflow_is_red(self):
        self.path = ".github/workflows/other.yml"
        self.assertEqual(PC.flake_rerun(self.pr([SHARD]), self.seen, self.log, self.att), [SHARD])
        self.assertEqual(self.reruns(), [])


if __name__ == "__main__":
    unittest.main()
