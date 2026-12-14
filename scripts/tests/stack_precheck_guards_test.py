"""stack-land targeted pre-check runs the repo-wide guard tests and the conftest collect scopes (dev-skills #196).
The selection functions are driven with fake changed-file lists; the remote groups script runs for real in a temp tree
with a fake `python` that records its argv (no pytest is executed)."""
import importlib.machinery, importlib.util, os, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_guards", "stack-land")
ENV = {"SIDE_TEST_HOST": "h", "SIDE_TEST_USER": "u", "SIDE_TEST_KEY": "k"}
GUARD_17500 = "repo_tests/compose_exposure_and_credentials_17500_test.py"
GUARD_NAME = "test_every_empty_credential_passthrough_has_a_reason"


class Selection(unittest.TestCase):
    def test_compose_change_has_no_sibling_candidates_so_the_guard_dir_is_what_selects_the_17500_guard(self):
        self.assertEqual(SL.targeted_candidates(["docker-compose.yml"]), [])
        self.assertEqual(SL.conftest_chains(["docker-compose.yml"]), [])
        self.assertEqual(SL.GUARD_DIR, "repo_tests")            # the guard session takes the whole directory

    def test_conftest_change_scopes_its_own_directory(self):
        self.assertEqual(SL.conftest_chains(["autobot-backend/agents/conftest.py"]), ["autobot-backend/agents"])
        self.assertEqual(SL.conftest_chains(["conftest.py"]), ["."])

    def test_source_change_scopes_nearest_conftest_below_a_root_only(self):
        self.assertEqual(SL.conftest_chains(["autobot-backend/agents/x.py"]),
                         ["autobot-backend/agents"])
        self.assertEqual(SL.conftest_chains(["autobot-backend/x.py", "README.md", "a.yml"]), [])

    def test_chains_are_deduplicated(self):
        got = SL.conftest_chains(["a/b/x.py", "a/b/y.py", "a/b/conftest.py"])
        self.assertEqual(got, ["a/b"])


class Remote(unittest.TestCase):
    def run_remote(self, chains, fail_on=None, tree=(), xdist=True):
        """Run the real groups script (own tests none) in a temp tree; fake python logs argv and fails when its argv
        contains `fail_on`."""
        s = SL.targeted_script(7, [], "t", "m" * 40, "h" * 40, chains)
        a, b = s.index("SLM_PY="), s.index('echo "@@PYTEST')
        with tempfile.TemporaryDirectory() as d:
            for f in ("repo_tests/x_test.py", *tree):
                (Path(d) / f).parent.mkdir(parents=True, exist_ok=True)
                (Path(d) / f).write_text("", encoding="utf-8")
            (Path(d) / "bin").mkdir()
            fake = Path(d) / "bin" / "python"
            fail = (f'case "$*" in *{fail_on}*) echo "ERROR {fail_on} - boom"; echo usage-tail; exit 2;; esac\n'
                    if fail_on else "")
            fake.write_text('#!/bin/bash\n[ "$1" = -c ] && exit ' + ("0" if xdist else "1") + '\n'
                            'echo "RAN $*" >&2\n' + fail + "exit 0\n")
            fake.chmod(0o755)
            prog = (f'cd {d}; W={d}/w; V={d}; R={d}; E={d}/ev; S=$SECONDS; SEL=(); SLM_PY={d}/bin/python; '
                    f'PATH={d}/bin:$PATH; mkdir -p $W.bt\n' + s[a:b] + 'echo "RC=$RC"\ncat $E/* 2>/dev/null; true\n')
            r = subprocess.run(["bash", "-uc", prog], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_every_run_executes_the_guard_dir_with_ci_markers_even_with_no_own_tests(self):
        out = self.run_remote([])
        self.assertIn("@@GROUP guards rc=0 n=1", out)
        self.assertIn("RC=0", out)

    def test_compose_change_fails_when_the_17500_guard_fails(self):
        out = self.run_remote(SL.conftest_chains(["docker-compose.yml"]), fail_on="repo_tests")
        self.assertIn("@@GROUP guards rc=2 n=1", out)
        self.assertIn("RC=2", out)
        self.assertIn("@@PTAIL [guards] usage-tail", out)

    def test_guard_session_uses_directory_marker_filter_and_xdist_when_installed(self):
        s = SL.guard_phase_script()
        self.assertIn(f"-m '{SL.GUARD_MARKERS}'", s)
        self.assertIn(f"-n {SL.GUARD_WORKERS} --dist loadscope", s)
        self.assertNotIn("--force", s)

    def test_conftest_change_collects_its_directory_and_a_plugin_load_failure_fails_the_run(self):
        chains = SL.conftest_chains(["autobot-backend/agents/conftest.py"])
        out = self.run_remote(chains, fail_on="--collect-only", tree=("autobot-backend/agents/conftest.py",))
        self.assertIn("@@GROUP collect:autobot-backend/agents rc=2 n=1", out)
        self.assertIn("RC=2", out)
        self.assertIn("@@PTAIL [collect:autobot-backend/agents] usage-tail", out)

    def test_source_change_collects_the_nearest_conftest_directory(self):
        chains = SL.conftest_chains(["autobot-backend/agents/deep/x.py"])
        out = self.run_remote(chains, tree=("autobot-backend/agents/conftest.py", "autobot-backend/conftest.py"))
        self.assertIn("@@GROUP collect:autobot-backend/agents rc=0 n=1", out)
        self.assertNotIn("collect:autobot-backend rc", out)

    def test_root_conftest_change_collects_every_root_with_a_conftest(self):
        out = self.run_remote(SL.conftest_chains(["conftest.py"]),
                              tree=("autobot-backend/conftest.py", "plugins/conftest.py"))
        for root in ("autobot-backend", "plugins"):
            self.assertIn(f"@@GROUP collect:{root} rc=0 n=1", out)

    def test_nested_scopes_collapse_into_the_outer_one(self):
        chains = SL.conftest_chains(["a/b/conftest.py", "a/b/c/conftest.py"])
        out = self.run_remote(chains, tree=("a/b/conftest.py", "a/b/c/conftest.py"))
        self.assertIn("collect:a/b rc=0", out)
        self.assertNotIn("collect:a/b/c", out)

    def test_script_is_valid_bash_and_skipped_without_a_guard_dir(self):
        s = SL.targeted_script(7, [], "t", "m" * 40, "h" * 40, ["a/b"])
        self.assertEqual(subprocess.run(["bash", "-n"], input=s, capture_output=True, text=True).returncode, 0)
        self.assertIn("[ -d repo_tests ]", s)


class Run(unittest.TestCase):
    def test_compose_only_pr_reaches_the_host_and_a_guard_failure_is_its_verdict(self):
        out = ("@@SEL 0\n@@GROUP guards rc=1 n=1\n@@FAIL FAILED " + GUARD_17500 +
               "::" + GUARD_NAME + " - AssertionError\n@@PYTEST rc=1 seconds=9\n")
        with mock.patch.dict(os.environ, ENV), \
                mock.patch.object(SL, "pr_changed_files", return_value=["docker-compose.yml"]), \
                mock.patch.object(SL, "pr_merge_info", return_value=("m", "h", "")), \
                mock.patch.object(SL, "ssh_run", return_value=(0, out)) as ssh, mock.patch("builtins.print"):
            self.assertEqual(SL.targeted_one(5), "fail " + GUARD_17500 + "::" + GUARD_NAME)
        ssh.assert_called_once()
        self.assertIn("repo_tests", ssh.call_args.args[0])

    def test_conftest_change_chain_reaches_the_remote_script(self):
        with mock.patch.dict(os.environ, ENV), \
                mock.patch.object(SL, "pr_changed_files", return_value=["plugins/conftest.py"]), \
                mock.patch.object(SL, "pr_merge_info", return_value=("m", "h", "")), \
                mock.patch.object(SL, "ssh_run", return_value=(0, "@@SEL 0\n@@PYTEST rc=0 seconds=1\n")) as ssh, \
                mock.patch("builtins.print"):
            SL.targeted_one(5)
        self.assertIn("CHAINS=(plugins)", ssh.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
