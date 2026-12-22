"""stack-land --precheck-only REF --paths (#210): exactly the named test files run, red = exit 3 with the failing ids
and kept evidence, a missing path or zero collected tests = setup failure (exit 3), no --paths = today's behaviour.
The remote script runs for real in bash against a temp tree; ssh itself is mocked."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("sl_paths", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_paths", ld))
ld.exec_module(SL)
ENV = {"SIDE_TEST_HOST": "h", "SIDE_TEST_USER": "u", "SIDE_TEST_KEY": "k"}


class Remote(unittest.TestCase):
    """paths_run_script executed by bash in a temp worktree, with the real pytest."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        self.w = self.t / "work" / "w1"
        (self.w / "pkg").mkdir(parents=True)
        (self.w / "pkg" / "ok_test.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
        (self.w / "pkg" / "bad_test.py").write_text("def test_bad():\n    assert 1 == 2\n", encoding="utf-8")
        (self.w / "pkg" / "none_test.py").write_text("x = 1\n", encoding="utf-8")
        # The host runs the script inside its venv, where `python` exists; a dev box may only have `python3`.
        self.bin = self.t / "bin"
        self.bin.mkdir()
        if shutil.which("python") is None:      # a `python` already on PATH (the venv's) has pytest: never shadow it
            (self.bin / "python").symlink_to(sys.executable)

    def run_paths(self, paths):
        script = (f'R="{self.t}"; W="{self.w}"; BT="{self.t}/bt"; SLM_PY="{sys.executable}"; export PATH="'
                  f'{self.bin}:$PATH"; cd "$W"\n' + SL.paths_run_script(paths))
        p = subprocess.run(["bash", "-c", script], capture_output=True, text=True, encoding="utf-8")
        return p.returncode, p.stdout

    def test_green_run_exits_zero(self):
        rc, out = self.run_paths(["pkg/ok_test.py"])
        self.assertEqual(rc, 0, out)
        self.assertIn("@@PYTEST rc=0", out)

    def test_red_run_names_the_failing_id_and_keeps_the_log(self):
        rc, out = self.run_paths(["pkg/ok_test.py", "pkg/bad_test.py"])
        self.assertNotEqual(rc, 0)
        res = SL.parse_precheck(out)
        self.assertEqual(res["pytest_rc"], 1)
        self.assertTrue(any("pkg/bad_test.py::test_bad" in f for f in res["fails"]), out)
        self.assertTrue(res["evid"], "a red run keeps its log under the evidence directory")
        self.assertTrue(list(Path(res["evid"][0].strip()).glob("*.log")))

    def test_only_the_named_files_run(self):
        rc, out = self.run_paths(["pkg/ok_test.py"])
        self.assertEqual(rc, 0, "bad_test.py was not named, so it must not run: " + out)

    def test_missing_path_is_a_setup_failure(self):
        rc, out = self.run_paths(["pkg/ok_test.py", "pkg/nope_test.py"])
        self.assertEqual(rc, 3)
        self.assertEqual(len(SL.parse_precheck(out)["setup"]), 1)
        self.assertNotIn("@@PYTEST rc=0", out)

    def test_zero_collected_is_a_setup_failure_not_green(self):
        rc, out = self.run_paths(["pkg/none_test.py"])
        self.assertEqual(rc, 3, out)
        self.assertIn("no tests collected", "".join(SL.parse_precheck(out)["setup"]))


class Local(unittest.TestCase):
    def test_without_paths_behaviour_is_unchanged(self):
        with mock.patch.object(SL, "run_precheck", return_value=True) as rp:
            self.assertEqual(SL.cmd_precheck_only("main"), 0)
        rp.assert_called_once_with("main", paths=None)

    def sent_scripts(self, out, call):
        sent = []
        def ssh(script, timeout=None):
            sent.append(script)
            return 0, out
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "ssh_run", ssh):
            call()
        return sent[0]

    def test_without_paths_the_full_precheck_script_is_sent(self):
        out = "@@REF " + "a" * 40 + "\n@@PYTEST rc=0 seconds=1\n@@AUDIT rc=0 seconds=1\n"
        script = self.sent_scripts(out, lambda: self.assertTrue(SL.run_precheck("main")))
        self.assertIn("python -m pytest repo_tests", script)
        self.assertIn("@@AUDIT", script)

    def test_paths_send_only_the_named_files(self):
        out = "@@REF " + "a" * 40 + "\n@@PYTEST rc=0 seconds=1\n"
        script = self.sent_scripts(
            out, lambda: self.assertEqual(SL.cmd_precheck_only("main", ["a/x_test.py", "b/y_test.py"]), 0))
        self.assertIn("a/x_test.py", script)
        self.assertNotIn("pytest repo_tests", script)
        self.assertNotIn("@@AUDIT", script)

    def test_red_paths_run_exits_3_printing_failing_ids(self):
        out = ("@@REF " + "a" * 40 + "\n@@PYTEST rc=1 seconds=1\n@@FAIL FAILED a/x_test.py::test_one - boom\n"
               "@@PTAIL 1 failed\n")
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "ssh_run", return_value=(1, out)), \
                mock.patch("builtins.print") as pr:
            self.assertEqual(SL.cmd_precheck_only("main", ["a/x_test.py"]), 3)
        self.assertIn("a/x_test.py::test_one", "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args))

    def test_remote_setup_failure_exits_3(self):
        with mock.patch.dict(os.environ, ENV), \
                mock.patch.object(SL, "ssh_run", return_value=(3, "@@SETUP no tests collected from: a/x_test.py\n")):
            with self.assertRaises(SystemExit) as cm:
                SL.cmd_precheck_only("main", ["a/x_test.py"])
        self.assertEqual(cm.exception.code, 3)

    def test_empty_or_escaping_paths_exit_3_before_ssh(self):
        for bad in ([], [""], ["/etc/passwd"], ["../x_test.py"], ["-k"]):
            with mock.patch.object(SL, "ssh_run") as ssh, self.assertRaises(SystemExit) as cm:
                SL.cmd_precheck_only("main", bad)
            self.assertEqual(cm.exception.code, 3, bad)
            ssh.assert_not_called()

    def test_paths_without_precheck_only_is_refused(self):
        ap = mock.Mock()
        a = mock.Mock(paths=["x"], precheck_only=None, plan=True)
        with mock.patch.object(SL, "check_land_flags"), self.assertRaises(SystemExit):
            SL.dispatch(ap, a)


if __name__ == "__main__":
    unittest.main()
