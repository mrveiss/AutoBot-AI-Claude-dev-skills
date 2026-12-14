"""stack-land short-check pre-check (dev-skills #194): the selection is read from the workflow at runtime, and a
repo-wide guard failure (symbol-fork cluster) fails the pre-check. The remote script runs for real in a temp dir;
only ssh, git and the state file are replaced."""
import importlib.machinery, importlib.util, os, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_short_check", "stack-land")
ENV = {"SIDE_TEST_HOST": "h", "SIDE_TEST_USER": "u", "SIDE_TEST_KEY": "k"}
FORK = ("FAILED repo_tests/symbol_fork_ratchet_17312_test.py::test_no_new_fork_clusters - AssertionError: "
        "1 new fork cluster(s): ['settle']. Give the new concept its own name (#17312).")


def workflow(body, other="echo WRONG-JOB"):
    """A ci.yml excerpt shaped like AutoBot-AI's: a decoy job with a same-named step, then short-check."""
    ind = lambda t: "".join(f"        {l}\n" if l else "\n" for l in t.splitlines())
    return ("name: CI\njobs:\n  other:\n    steps:\n    - name: Fast guards\n      run: |\n" + ind(other) +
            "  short-check:\n    name: short-check\n    steps:\n    - name: Install\n"
            "      run: |\n        pip install x\n"
            "    - name: Fast guards\n      run: |\n" + ind(body) +
            "    - name: After\n      run: |\n        echo AFTER\n  later:\n    steps: []\n")


class Harness:
    """Run the real remote script (setup replaced by a temp tree holding the workflow) and parse its output."""
    def drive(self, wf, st=None, short=True):
        with tempfile.TemporaryDirectory() as d:
            setup = (f'set -u\nR={d}/r; W={d}/w; mkdir -p "$R" "$W/.github/workflows"; cd "$W"\n'
                     f'cat >.github/workflows/ci.yml <<\'WF\'\n{wf}WF\necho "@@REF {"a" * 40}"\n')
            real = lambda script, timeout=None: (lambda r: (r.returncode, r.stdout + r.stderr))(
                subprocess.run(["bash", "-s"], input=script, capture_output=True, text=True))
            st = st or {"id": "s", "branch": "stack/s", "tip": "t" * 40, "base": "m" * 40, "prs": [
                {"pr": 11, "head": "h11"}, {"pr": 12, "head": "h12"}]}
            files = {"h11": "repo_tests/symbol_fork_ratchet_17312_test.py\n", "h12": "svc/new.py\n"}
            with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "precheck_setup_script", return_value=setup), \
                    mock.patch.object(SL, "ssh_run", real), mock.patch.object(SL, "save"), \
                    mock.patch.object(SL, "git", lambda *a, check=False: (0, files.get(a[-1].split("...")[-1], ""),
                                                                          "")), \
                    mock.patch("builtins.print") as pr:
                ok = SL.run_precheck("stack/s", st, short=short)
            return ok, st, "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args)


class Selection(Harness, unittest.TestCase):
    def extract(self, wf):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ci.yml"
            p.write_text(wf, encoding="utf-8")
            r = subprocess.run(["awk", "-v", f"job={SL.SHORT_CHECK_JOB}", "-v", f"step={SL.SHORT_CHECK_STEP}",
                                SL.SHORT_CHECK_AWK, str(p)], capture_output=True, text=True)
        return r.stdout

    def test_selection_is_the_step_body_of_the_short_check_job_only(self):
        body = self.extract(workflow("sed -e 's/#.*//' list.txt \\\n  | xargs python -m pytest -m \"not reach_floor\""))
        self.assertIn('xargs python -m pytest -m "not reach_floor"', body)
        self.assertTrue(body.startswith("sed -e"))               # dedented by the YAML block indent
        for other in ("WRONG-JOB", "pip install", "AFTER"):
            self.assertNotIn(other, body)

    def test_selection_follows_the_workflow_not_a_copy(self):
        """Edit the workflow, the selection that runs changes: there is no second list in stack-land."""
        seen = [self.extract(workflow(f"echo {m}")).strip() for m in ("SELECTION-ONE", "SELECTION-TWO")]
        self.assertEqual(seen, ["echo SELECTION-ONE", "echo SELECTION-TWO"])
        ok, _, _ = self.drive(workflow('echo "FAILED repo_tests/a_test.py::t - x"\nexit 1'))
        self.assertFalse(ok)                                   # and what the workflow says to run is what decides

    def test_missing_step_is_a_setup_failure_not_a_pass(self):
        with self.assertRaises(SystemExit) as cm:
            self.drive("name: CI\njobs:\n  short-check:\n    steps: []\n")
        self.assertEqual(cm.exception.code, 3)

    def test_script_syntax(self):
        r = subprocess.run(["bash", "-n"], input=SL.short_check_run_script("m" * 40, 3), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class ForkClusterFailure(Harness, unittest.TestCase):
    def test_green_selection_passes(self):
        ok, _, out = self.drive(workflow("echo 630 passed"))
        self.assertTrue(ok)
        self.assertIn("short-check selection rc=0", out)

    def test_fork_cluster_failure_fails_the_precheck_and_is_attributed(self):
        body = ("cat <<'EOF'\n=========== FAILURES ===========\n_____ test_no_new_fork_clusters _____\n"
                "repo_tests/symbol_fork_ratchet_17312_test.py:40: AssertionError\n"
                "E   AssertionError: 1 new fork cluster(s): ['settle']\n"
                "=========== short test summary info ===========\nEOF\n"
                f"echo \"{FORK}\"\nexit 1")
        ok, st, out = self.drive(workflow(body))
        self.assertFalse(ok)
        self.assertIn("PRECHECK FAILED (short-check)", out)
        self.assertIn("test_no_new_fork_clusters", out)
        self.assertEqual(sorted(st["ejections"]), ["11"])         # the member whose diff holds the failing test file
        self.assertIn("new fork cluster", "\n".join(st["ejections"]["11"]["block"]))

    def test_unattributable_failure_goes_to_the_stack(self):
        ok, st, _ = self.drive(workflow('echo "FAILED repo_tests/elsewhere_test.py::t - boom"\nexit 1'))
        self.assertFalse(ok)
        self.assertEqual(sorted(st["ejections"]), ["stack"])

    def test_gate_runs_short_check_for_a_targeted_build_and_blocks_dispatch(self):
        st = {"id": "s", "branch": "stack/s", "prs": [], "short_check": True}
        with mock.patch.object(SL, "run_precheck", return_value=False) as rp:
            self.assertFalse(SL.gate_precheck(st))
        rp.assert_called_once_with("stack/s", st, short=True)

    def test_build_records_short_check_for_targeted_builds(self):
        self.assertIn("short_check", Path(SCRIPTS / "stack-land").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
