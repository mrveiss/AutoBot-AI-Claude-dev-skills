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

    def test_a_group_at_rc_1_without_a_parsed_failure_is_a_failure(self):
        out = "@@GROUP a rc=1 n=1\n@@GROUP b rc=124 n=1\n@@PYTEST rc=124 seconds=600\n"
        self.assertTrue(SL.targeted_verdict(out)[0].startswith("fail"))

    def test_a_vitest_failure_beside_a_pytest_timeout_is_a_failure(self):
        for vrc in (1, 2):
            out = TIMEOUT + f"@@VITEST rc={vrc}\n"
            self.assertTrue(SL.targeted_verdict(out)[0].startswith("fail"), vrc)

    def test_the_kill_rc_137_counts_as_a_timeout(self):
        out = "@@GROUP a rc=137 n=1\n@@PYTEST rc=137 seconds=600\n"
        self.assertTrue(SL.targeted_verdict(out)[0].startswith("inconclusive"))

    def test_a_failure_seen_before_the_timeout_is_a_failure(self):
        out = TIMEOUT.replace("@@PYTEST", "@@FAILBT repo_tests\n@@PYTEST")
        v, _ = SL.targeted_verdict(out)
        self.assertEqual(v, "fail repo_tests:failed-before-timeout")

    def test_the_remote_script_scans_the_whole_log_of_a_timed_out_group(self):
        s = SL.targeted_script(7, ["repo_tests/c_test.py"], "t", "m" * 40, "h" * 40)
        self.assertIn('[ "$r" -eq 124 ] && grep -qE', s)
        self.assertIn('"$GL" && echo "@@FAILBT $g"', s)
        self.assertEqual(subprocess.run(["bash", "-n"], input=s, capture_output=True, text=True).returncode, 0)

    def test_the_progress_pattern_sees_f_and_e_only_in_progress_lines(self):
        def hit(log):
            return subprocess.run(["grep", "-qE", SL.TIMEOUT_PROGRESS_FAIL], input=log, text=True).returncode == 0
        self.assertTrue(hit("....F.....  [ 30%]\n......  [ 49%]\n"))
        self.assertTrue(hit("E\n"))
        self.assertFalse(hit("......  [ 49%]\nssss\nFAILED to connect\nF is for fail\n"))

    def test_a_vitest_timeout_is_inconclusive_too(self):
        v, _ = SL.targeted_verdict("@@VITEST rc=124\n")
        self.assertTrue(v.startswith("inconclusive: timed out"))

    def test_a_known_red_record_is_never_made_of_a_timeout(self):
        self.assertFalse(SL.attributed_failure("inconclusive: timed out after 600s at 49%"))


class Build(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(SL, "STATE", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def test_a_timed_out_member_is_deferred_not_dropped_as_failed(self):
        res = {1: "pass", 2: "inconclusive: timed out after 600s at 49%", 3: "fail t_test.py::a"}
        with mock.patch.object(SL, "targeted_run", return_value=res), mock.patch("builtins.print") as pr:
            dropped = {}
            kept = SL.drop_targeted_failures([(1, "h1"), (2, "h2"), (3, "h3")], dropped)
        self.assertEqual(sorted(dropped), [2, 3])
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

    def test_a_build_with_a_real_failure_beside_a_timeout_is_refused_rc_1(self):
        res = {1: "fail a::b", 2: "inconclusive: timed out after 600s"}
        with mock.patch.object(SL, "targeted_run", return_value=res), mock.patch("builtins.print"), \
                self.assertRaises(SystemExit) as cm:
            SL.prebuild_prechecks([(1, "h"), (2, "h")], False, False, True)
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("every member failed", cm.exception.msg)

    def test_the_streak_counts_escalates_at_the_cap_and_resets_on_pass_or_fail(self):
        with mock.patch.object(SL, "INCONCLUSIVE_CAP", 3), mock.patch("builtins.print") as pr:
            got = [SL.inconclusive_streak(5, "inconclusive: timed out") for _ in range(3)]
            self.assertEqual(got, [1, 2, 3])
            self.assertIn("ESCALATE #5", str(pr.call_args_list[-1]))
            self.assertEqual(pr.call_count, 1)             # only the third announced
            SL.inconclusive_streak(5, "skipped no-tests")
            self.assertEqual(SL.inconclusive_streak(5, "inconclusive: x"), 4)
            SL.inconclusive_streak(5, "pass")
            self.assertEqual(SL.inconclusive_streak(5, "inconclusive: x"), 1)
            SL.inconclusive_streak(5, "fail a::b")
            self.assertEqual(SL.inconclusive_streak(5, "inconclusive: x"), 1)

    def test_the_same_head_accumulates_and_a_new_head_starts_from_zero(self):
        (Path(SL.STATE) / ".inconclusive-5").write_text("9", encoding="utf-8")      # legacy per-PR key: ignored, dropped
        with mock.patch("builtins.print"):
            got = [SL.inconclusive_streak(5, "inconclusive: x", "aaa") for _ in range(3)]
            self.assertEqual(got, [1, 2, 3])
            self.assertEqual(SL.inconclusive_streak(5, "inconclusive: x", "bbb"), 1)    # fixed push: fresh streak
            self.assertEqual(SL.inconclusive_streak(5, "inconclusive: x", "bbb"), 2)
            self.assertEqual(SL.inconclusive_streak(6, "inconclusive: x", "bbb"), 1)    # other PR untouched
            self.assertEqual(SL.inconclusive_streak(5, "inconclusive: x", "aaa"), 1)    # the old head's marker is gone
        self.assertFalse((Path(SL.STATE) / ".inconclusive-5").exists())

    def test_one_marker_that_cannot_be_unlinked_is_named_and_the_rest_still_clear(self):
        state = Path(SL.STATE)
        state.mkdir(parents=True, exist_ok=True)
        bad, good = state / ".inconclusive-5-aaa", state / ".inconclusive-5-bbb"
        for m in (bad, good):
            m.write_text("2", encoding="utf-8")
        real = Path.unlink

        def flaky(self, missing_ok=False):
            if self.name == bad.name:
                raise PermissionError("denied")
            return real(self, missing_ok=missing_ok)
        with mock.patch.object(Path, "unlink", flaky), mock.patch("sys.stderr") as err:
            SL.inconclusive_streak(5, "pass")
        self.assertFalse(good.exists())
        self.assertTrue(bad.exists())
        self.assertIn(bad.name, "".join(c.args[0] for c in err.write.call_args_list))

    def test_a_pass_clears_the_streak_of_every_head(self):
        with mock.patch("builtins.print"):
            SL.inconclusive_streak(5, "inconclusive: x", "aaa")
            SL.inconclusive_streak(5, "pass", "aaa")
            self.assertEqual(SL.inconclusive_streak(5, "inconclusive: x", "aaa"), 1)

    def test_the_cap_is_env_backed(self):
        self.assertEqual(SL.INCONCLUSIVE_CAP, 5)
        self.assertIn('env_int("STACK_LAND_INCONCLUSIVE_CAP"', (SCRIPTS / "stack-land").read_text(encoding="utf-8"))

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

    def test_the_exit_code_is_the_one_landing_loop_defers_on(self):
        self.assertEqual(SL.INFRA_RC, 76)    # landing_loop_test: report_build with rc 76 emits `build-deferred`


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
