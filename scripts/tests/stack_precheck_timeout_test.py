"""#291: a targeted pre-check that hits its time limit (rc 124) is INCONCLUSIVE, never a member failure: the member is
deferred to the next build and an all-timeout build exits INFRA_RC (landing-loop reads that as `build-deferred`). The
busy guard (#154, hardware-only since #257) is in the remote script of every targeted run, whatever the lane."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, os, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_timeout", "stack-land")
TIMEOUT = ("@@SEL 40\n@@GROUP repo_tests rc=124 n=40\n@@PTAIL [repo_tests] ....  [ 49%]\n"
           "@@PYTEST rc=124 seconds=600\n")


class Verdict(unittest.TestCase):
    def test_a_timeout_is_inconclusive_with_seconds_and_percent(self):
        v, _ = SL.targeted_verdict(TIMEOUT)
        self.assertEqual(v, f"inconclusive: timed out after {SL.TARGETED_TIMEOUT}s at 49%")
        self.assertFalse(v.startswith("fail"))

    def test_the_percent_is_left_out_when_unknown(self):
        v, _ = SL.targeted_verdict("@@GROUP repo_tests rc=124 n=1\n@@PYTEST rc=124 seconds=600\n")
        self.assertEqual(v, f"inconclusive: timed out after {SL.TARGETED_TIMEOUT}s")

    def test_a_timeout_beside_a_named_failure_is_still_a_failure(self):
        out = TIMEOUT.replace("@@PYTEST", "@@FAIL FAILED a/x_test.py::test_one - boom\n@@PYTEST")
        self.assertTrue(SL.targeted_verdict(out)[0].startswith("fail a/x_test.py::test_one"))

    def test_a_timeout_beside_a_crashed_group_is_still_a_failure(self):
        out = "@@GROUP a rc=2 n=1\n@@GROUP b rc=124 n=1\n@@PYTEST rc=124 seconds=600\n"
        self.assertTrue(SL.targeted_verdict(out)[0].startswith("fail"))

    def test_a_vitest_timeout_is_inconclusive_too(self):
        v, _ = SL.targeted_verdict("@@VITEST rc=124\n")
        self.assertTrue(v.startswith("inconclusive: timed out"))

    def test_a_known_red_record_is_never_made_of_a_timeout(self):
        self.assertFalse(SL.attributed_failure("inconclusive: timed out after 600s at 49%"))


class Build(unittest.TestCase):
    def setUp(self):
        SL.INCONCLUSIVE.clear()
        self.addCleanup(SL.INCONCLUSIVE.clear)

    def test_a_timed_out_member_is_deferred_not_dropped_as_failed(self):
        res = {1: "pass", 2: "inconclusive: timed out after 600s at 49%", 3: "fail t_test.py::a"}
        with mock.patch.object(SL, "targeted_run", return_value=res), mock.patch("builtins.print") as pr:
            kept = SL.drop_targeted_failures([(1, "h1"), (2, "h2"), (3, "h3")])
        shown = "\n".join(str(c.args[0]) for c in pr.call_args_list)
        self.assertEqual(kept, [(1, "h1")])
        self.assertIn("DEFERRED #2: precheck inconclusive: timed out after 600s at 49%", shown)
        self.assertNotIn("DROPPED #2", shown)
        self.assertIn("DROPPED #3", shown)

    def test_a_build_of_only_timeouts_exits_infra_rc_and_never_says_failed(self):
        res = {23579: "inconclusive: timed out after 600s at 49%"}
        with mock.patch.object(SL, "targeted_run", return_value=res), mock.patch("builtins.print"), \
                self.assertRaises(SystemExit) as cm:
            SL.prebuild_prechecks([(23579, "h")], False, False, True)
        self.assertEqual(cm.exception.code, SL.INFRA_RC)
        self.assertIn("build deferred", cm.exception.msg)
        self.assertNotIn("every member failed", cm.exception.msg)

    def test_a_build_of_only_failures_is_still_refused(self):
        with mock.patch.object(SL, "targeted_run", return_value={1: "fail a::b"}), mock.patch("builtins.print"), \
                self.assertRaises(SystemExit) as cm:
            SL.prebuild_prechecks([(1, "h")], False, False, True)
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("every member failed", cm.exception.msg)

    def test_standalone_precheck_exits_infra_rc_on_a_timeout_only(self):
        with mock.patch.object(SL, "targeted_run", return_value={1: "pass", 2: "inconclusive: timed out"}):
            self.assertEqual(SL.cmd_precheck_targeted([1, 2]), SL.INFRA_RC)
        with mock.patch.object(SL, "targeted_run", return_value={1: "fail a::b", 2: "inconclusive: timed out"}):
            self.assertEqual(SL.cmd_precheck_targeted([1, 2]), 3)

    def test_landing_loop_reads_the_exit_as_build_deferred(self):
        self.assertEqual(SL.INFRA_RC, 76)    # landing-loop RC_INFRA: report_build emits `build-deferred` for it
        self.assertIn("RC_INFRA = 76", (SCRIPTS / "landing-loop").read_text(encoding="utf-8"))


class GuardEveryLane(unittest.TestCase):
    """#154/#257: the targeted script (the one path every lane, hosted or self-hosted, runs on the host) opens with the
    busy guard; the runner-job clause is opt-in by owner decision (2026-12-20), and when on it refuses with exit 5."""
    def script(self):
        return SL.targeted_script(9, ["repo_tests/c_test.py"], "t", "m" * 40, "h" * 40)

    def test_the_guard_precedes_any_fetch_or_worktree(self):
        s = self.script()
        self.assertLess(s.index("@@BUSY"), s.index("fetch"))
        self.assertLess(s.index("@@BUSY"), s.index("worktree add"))

    def run_guard(self, refuse):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "pgrep"
            fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")     # a Runner.Worker is running
            fake.chmod(0o755)
            with mock.patch.object(SL, "PRECHECK_REFUSE_ON_RUNNER", refuse), \
                    mock.patch.object(SL, "PRECHECK_MAX_LOAD", "1000"), mock.patch.object(SL, "PRECHECK_MIN_MEM_MB", 1):
                guard = SL.guard_script()
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
            return subprocess.run(["bash", "-s"], input=guard, capture_output=True, text=True, env=env)

    def test_an_active_runner_job_refuses_when_the_clause_is_on(self):
        r = self.run_guard(True)
        self.assertEqual(r.returncode, 5)
        self.assertIn("@@BUSY", r.stdout)
        self.assertIn("CI runner job active", r.stdout)

    def test_an_active_runner_job_alone_does_not_refuse_by_default(self):
        self.assertEqual(self.run_guard(False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
