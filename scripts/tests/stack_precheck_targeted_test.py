"""stack-land targeted pre-check (dev-skills #157): selection, transport script, verdicts, wiring. ssh/gh are fakes."""
import importlib.machinery, importlib.util, os, subprocess, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_targeted", "stack-land")
ENV = {"SIDE_TEST_HOST": "h", "SIDE_TEST_USER": "u", "SIDE_TEST_KEY": "k"}
PASS = "@@SEL 2\n@@PYTEST rc=0 seconds=4\n"
FAIL = ("@@SEL 2\n@@PYTEST rc=1 seconds=4\n@@FAIL FAILED a/x_test.py::test_one - boom\n"
        "@@FAIL ERROR b/y_test.py::TestK::test_two - bad\n")


class Selection(unittest.TestCase):
    def test_changed_tests_siblings_and_guard_map(self):
        got = SL.targeted_candidates(["svc/mod.py", "svc/other_test.py",
                                      "pipeline-scripts/preboard_guard_lane_skips.py", "README.md"])
        self.assertEqual(got[:3], ["svc/mod_test.py", "svc/test_mod.py", "svc/other_test.py"])
        self.assertIn("pipeline-scripts/preboard_guard_lane_skips_test.py", got)
        self.assertEqual(got.count("repo_tests/preboard_guard_lane_21359_test.py"), 1)    # declared once, de-duplicated

    def test_non_python_source_has_no_candidates(self):
        self.assertEqual(SL.targeted_candidates(["docs/a.md", "ui/x.vue"]), [])

    def test_guard_table_keys(self):
        keys = dict(SL.GUARD_TESTS)
        self.assertEqual(keys["*_test.py"], "repo_tests/preboard_guard_lane_21359_test.py")
        self.assertEqual(keys["pipeline-scripts/preboard_guard_lane_skips.py"], keys["*_test.py"])


class Script(unittest.TestCase):
    def script(self):
        return SL.targeted_script(7, ["a_test.py", "b/test_c.py"], "t", "m" * 40, "h" * 40)

    def test_uses_existing_mirror_worktree_and_never_clones_or_installs(self):
        s = self.script()
        for needle in ("refs/pull/7/merge", "stale-merge-ref", "no-merge-ref",
                       "worktree add -q --detach", "worktree remove", "mirror-missing", "no-venv",
                       "too-many", "ionice -c3", "renice -n 19", "@@BUSY"):
            self.assertIn(needle, s)
        for banned in ("git clone", "pip", "venv ", "--force", "worktree remove -f"):
            self.assertNotIn(banned, s)
        self.assertLess(s.index("@@BUSY"), s.index("worktree add"))
        self.assertNotIn("refs/pull/7/head", s)          # never the head alone
        self.assertIn("m" * 40, s)
        self.assertIn("h" * 40, s)

    def test_bash_syntax_is_valid(self):
        r = subprocess.run(["bash", "-n"], input=self.script(), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class MergeRef(unittest.TestCase):
    def info(self, rc, out):
        with mock.patch.object(SL, "gh_api", return_value=(rc, out, "")):
            return SL.pr_merge_info(3)

    def test_mergeable_returns_shas(self):
        self.assertEqual(self.info(0, "aaa\tbbb\ttrue\n"), ("aaa", "bbb", ""))

    def test_conflicting(self):
        self.assertEqual(self.info(0, "aaa\tbbb\tfalse\n")[2], "conflicting")

    def test_missing_merge_ref_or_unknown_or_api_error(self):
        self.assertEqual(self.info(0, "\tbbb\ttrue\n")[2], "no-merge-ref")
        self.assertEqual(self.info(0, "aaa\tbbb\tnull\n")[2], "no-merge-ref")
        self.assertEqual(self.info(1, "")[2], "no-merge-ref")

    def test_stale_and_missing_verdicts_from_host(self):
        self.assertEqual(SL.targeted_verdict("@@SKIP stale-merge-ref\n")[0], "skipped stale-merge-ref")
        self.assertEqual(SL.targeted_verdict("@@SKIP no-merge-ref\n")[0], "skipped no-merge-ref")

    def test_script_verifies_parents_against_main_and_head(self):
        r = subprocess.run(["bash", "-n"], input=SL.targeted_script(7, ["a_test.py"], "t", "m1", "h1"),
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_skip_never_reaches_the_host(self):
        for skip in ("conflicting", "no-merge-ref"):
            with mock.patch.dict(os.environ, ENV), \
                    mock.patch.object(SL, "pr_changed_files", return_value=["a_test.py"]), \
                    mock.patch.object(SL, "pr_merge_info", return_value=("", "", skip)), \
                    mock.patch.object(SL, "ssh_run") as ssh:
                self.assertEqual(SL.targeted_one(1), f"skipped {skip}")
            ssh.assert_not_called()


class Verdict(unittest.TestCase):
    def test_pass_fail_skipped(self):
        self.assertEqual(SL.targeted_verdict(PASS), ("pass", []))
        self.assertEqual(SL.targeted_verdict(FAIL)[0], "fail a/x_test.py::test_one b/y_test.py::TestK::test_two")
        self.assertEqual(SL.targeted_verdict("@@SKIP too-many\n")[0], "skipped too-many")
        self.assertEqual(SL.targeted_verdict("@@SKIP mirror-missing\n")[0], "skipped mirror-missing")
        self.assertEqual(SL.targeted_verdict("@@PYTEST rc=124 seconds=9\n")[0], "fail timeout")

    def test_dirty_worktree_reported(self):
        self.assertEqual(SL.targeted_verdict(PASS + "@@DIRTY /w/x\n")[1], ["/w/x"])

    def test_busy_refuses(self):
        with self.assertRaises(SystemExit) as cm:
            SL.targeted_verdict("@@BUSY CI runner job active;\n")
        self.assertEqual(cm.exception.code, 5)


class Run(unittest.TestCase):
    def run_cmd(self, outs, files=("x_test.py",)):
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "pr_changed_files", return_value=list(files)), \
                mock.patch.object(SL, "pr_merge_info", return_value=("m", "h", "")), \
                mock.patch.object(SL, "ssh_run", side_effect=[(0, o) for o in outs]) as ssh, \
                mock.patch("builtins.print") as pr:
            rc = SL.cmd_precheck_targeted([1, 2])
        return rc, ssh, "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args)

    def test_standalone_prints_one_verdict_per_pr_sequentially(self):
        rc, ssh, out = self.run_cmd([PASS, FAIL])
        self.assertEqual(rc, 3)
        self.assertEqual(ssh.call_count, 2)
        self.assertIn("#1: pass", out)
        self.assertIn("#2: fail a/x_test.py::test_one", out)

    def test_skips_do_not_fail(self):
        rc, _, out = self.run_cmd(["@@SKIP no-venv\n", PASS])
        self.assertEqual(rc, 0)
        self.assertIn("#1: skipped no-venv", out)

    def test_no_candidates_never_reaches_the_host(self):
        rc, ssh, out = self.run_cmd([], files=("docs/a.md",))
        self.assertEqual(rc, 0)
        ssh.assert_not_called()
        self.assertIn("#1: skipped no-tests", out)

    def test_missing_env_refuses(self):
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(SystemExit) as cm:
            SL.targeted_run([1])
        self.assertEqual(cm.exception.code, 4)

    def test_ssh_down_refuses(self):
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "pr_changed_files", return_value=["a_test.py"]), \
                mock.patch.object(SL, "pr_merge_info", return_value=("m", "h", "")), \
                mock.patch.object(SL, "ssh_run", return_value=(255, "no route")), self.assertRaises(SystemExit) as cm:
            SL.targeted_one(1)
        self.assertEqual(cm.exception.code, 4)


class Build(unittest.TestCase):
    def test_failing_member_dropped_rest_continue(self):
        verdicts = {1: "pass", 2: "fail t_test.py::a", 3: "skipped no-venv"}
        with mock.patch.object(SL, "targeted_run", return_value=verdicts), mock.patch("builtins.print") as pr:
            kept = SL.drop_targeted_failures([(1, "h1"), (2, "h2"), (3, "h3")])
        self.assertEqual(kept, [(1, "h1"), (3, "h3")])
        self.assertIn("DROPPED #2: precheck fail t_test.py::a", str(pr.call_args))

    def test_cmd_build_runs_targeted_before_scratch_and_dies_if_none_left(self):
        with mock.patch.object(SL, "plan_prs", return_value=([(1, "h")], "")), \
                mock.patch.object(SL, "drop_targeted_failures", return_value=[]), \
                mock.patch.object(SL, "ensure_scratch") as es, self.assertRaises(SystemExit):
            SL.cmd_build([1], 8, False, False, True)
        es.assert_not_called()

    def test_flag_parses_with_and_without_build(self):
        p = SL.build_parser()
        self.assertTrue(p.parse_args(["--precheck-targeted", "1", "2"]).precheck_targeted)
        a = p.parse_args(["--build", "--precheck-targeted", "1"])
        self.assertTrue(a.build and a.precheck_targeted)
        self.assertIn("--precheck-targeted", p.format_help())

    def test_standalone_main_dispatch(self):
        with mock.patch.object(SL, "cmd_precheck_targeted", return_value=0) as c, \
                mock.patch("sys.argv", ["stack-land", "--precheck-targeted", "5", "6"]), \
                mock.patch.object(SL, "STATE", Path("/tmp/sl-targeted-state")):
            self.assertEqual(SL.main(), 0)
        c.assert_called_once_with([5, 6])


if __name__ == "__main__":
    unittest.main()
