"""stack-land guard pre-check (dev-skills #196): the repo_tests/ guards run ONCE per stack on its tip, a red guard is
attributed per member merge step, a guard red on the base ejects nobody, and timeout / budget / missing dependency are
INFRA (exit 4) verdicts. The remote script runs for real over a temp git repo with a fake `python` (no pytest runs)."""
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
GUARD_17500 = ("repo_tests/compose_exposure_and_credentials_17500_test.py"
               "::test_every_empty_credential_passthrough_has_a_reason")
A, B = "repo_tests/a_test.py::t1", "repo_tests/b_test.py::t2"
CONF = "autobot-backend/agents"
# the fake interpreter: `-c import X` fails for X in $MISSING; a guard-dir run (arg `repo_tests`) sleeps $SLEEP, then
# fails every id in ./FAILS (a tracked file, so it differs per commit); an id run fails the ids of its args found in
# FAILS; --collect-only <dir> fails when <dir> is listed in ./CFAILS.
SHIM = r'''#!/bin/bash
echo "$*" >>"$LOG"
if [ "$1" = -c ]; then case " $MISSING " in *" ${2#import } "*) exit 1;; esac; exit 0; fi
case " $* " in *" --collect-only "*) for a in "$@"; do
    grep -qx "$a" CFAILS 2>/dev/null && { echo "ImportError while loading conftest in $a"; exit 2; }; done
  exit 0;; esac
want=""; for a in "$@"; do [ "$a" = repo_tests ] && { want=ALL; [ -n "${SLEEP:-}" ] && sleep "$SLEEP"; }; done
rc=0; out=""; [ -f FAILS ] && while read -r id; do [ -n "$id" ] || continue
  if [ "$want" = ALL ] || [[ " $* " == *" $id "* ]]; then out="$out$id"$'\n'; rc=1; fi; done <FAILS
if [ "$rc" -ne 0 ]; then echo "=== FAILURES ==="; while read -r id; do [ -n "$id" ] || continue
  echo "___ ${id##*::} ___"; echo "${id%%::*}:3: AssertionError"; echo "E   boom"; done <<<"$out"
  echo "=== short test summary info ==="
  while read -r id; do [ -n "$id" ] && echo "FAILED $id - boom"; done <<<"$out"; fi
exit $rc
'''


def git(d, *a):
    cfg = ["-c", "user.name=t", "-c", "user.email=t@t"]
    r = subprocess.run(["git", "-C", d, *cfg, *a], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def make_repo(d, steps, repo_tests=True):
    """A repo whose commit 0 is the base and commit i the merge step of member i; steps[i] = (FAILS, CFAILS)."""
    git(d, "init", "-q")
    shas = []
    for i, (fails, cfails) in enumerate(steps):
        files = {"FAILS": fails + "\n", "CFAILS": cfails + "\n", f"{CONF}/conftest.py": "", "keep": str(i)}
        if repo_tests:
            files |= {"repo_tests/x_test.py": "", "repo_tests/a_test.py": "", "repo_tests/b_test.py": "",
                       GUARD_17500.split("::")[0]: ""}
        for f, text in files.items():
            (Path(d) / f).parent.mkdir(parents=True, exist_ok=True)
            (Path(d) / f).write_text(text, encoding="utf-8")
        git(d, "add", "-A"), git(d, "commit", "-q", "-m", f"s{i}")
        shas.append(git(d, "rev-parse", "HEAD"))
    return shas


class Stack:
    """Run the real remote guard script (setup replaced by a prelude) over a temp repo and drive run_guards on it."""
    def drive(self, steps, env=None, files=None, repo_tests=True):
        env = env or {}
        with tempfile.TemporaryDirectory() as d:
            repo = f"{d}/w"
            os.mkdir(repo)
            shas = make_repo(repo, steps, repo_tests)
            Path(d, "v", "bin").mkdir(parents=True)
            shim = Path(d, "v", "bin", "python")
            shim.write_text(SHIM, encoding="utf-8")
            shim.chmod(0o755)
            self.log = Path(d, "log")
            self.log.write_text("", encoding="utf-8")
            prelude = f'set -u\nR={d}/r; W={repo}; V={d}/v; mkdir -p "$R"; cd "$W"; export PATH="$V/bin:$PATH"\n'
            def real(script, timeout=None):
                r = subprocess.run(["bash", "-s"], input=script, capture_output=True, text=True,
                                   env={**os.environ, "LOG": str(self.log), "MISSING": "", **env})
                self.remote = r.stdout + r.stderr
                return r.returncode, self.remote
            st = {"id": "s", "branch": "stack/s", "tip": shas[-1], "base": shas[0], "diff_base": shas[0],
                  "prs": [{"pr": 10 + i, "head": f"h{10 + i}", "merge_sha": sha} for i, sha in enumerate(shas[1:], 1)]}
            files = files or {f"h{10 + i}": "svc/x.py\n" for i in range(1, len(shas))}
            gitfake = lambda *a, check=False: (0, files.get(a[-1].split("...")[-1], ""), "")
            with mock.patch.dict(os.environ, ENV), \
                    mock.patch.object(SL, "precheck_setup_script", return_value=prelude), \
                    mock.patch.object(SL, "ssh_run", real), mock.patch.object(SL, "save"), \
                    mock.patch.object(SL, "git", gitfake), mock.patch("builtins.print") as pr:
                try:
                    ok = SL.run_guards(st)
                except SystemExit as e:
                    ok = e.code
                self.out = "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args)
            self.log_text = self.log.read_text(encoding="utf-8")
            self.guard_sessions = self.log_text.count("pytest repo_tests -m")
            self.evidence = sorted(p.name for p in Path(d, "r", "evidence").glob("*/*"))
            return ok, st, shas


class Selection(unittest.TestCase):
    def test_compose_and_conftest_changes_need_guards_docs_only_does_not(self):
        self.assertTrue(SL.guards_needed(["docker-compose.yml"]))                 # the L4 class: no .py in the PR
        self.assertTrue(SL.guards_needed([f"{CONF}/conftest.py", "README.md"]))   # the L3 class
        self.assertFalse(SL.guards_needed(["docs/a.md", "README.md"]))
        self.assertFalse(SL.guards_needed([]))

    def test_conftest_chains(self):
        self.assertEqual(SL.conftest_chains([f"{CONF}/conftest.py"]), [CONF])
        self.assertEqual(SL.conftest_chains(["conftest.py", "docker-compose.yml"]), ["."])
        self.assertEqual(SL.conftest_chains([f"{CONF}/deep/x.py"]), [f"{CONF}/deep:{CONF}"])
        self.assertEqual(SL.conftest_chains(["autobot-backend/x.py", "a.yml"]), [])
        self.assertEqual(SL.conftest_chains(["a/b/x.py", "a/b/y.py"]), ["a/b"])

    def test_targeted_per_pr_selection_is_unchanged_no_guards_per_pr(self):
        self.assertEqual(SL.targeted_candidates(["docker-compose.yml"]), [])
        self.assertNotIn("repo_tests -m", SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40))


class OncePerStack(Stack, unittest.TestCase):
    def test_green_stack_runs_the_guard_dir_once_for_all_members_and_no_scan(self):
        ok, st, _ = self.drive([("", "")] * 4)
        self.assertTrue(ok)
        self.assertEqual(self.guard_sessions, 1)                  # 3 members, ONE guard session
        self.assertNotIn("::", self.log_text)   # green: no attribution re-runs
        self.assertNotIn("ejections", st)

    def test_compose_change_failing_the_17500_guard_ejects_only_the_member_whose_step_turned_it_red(self):
        ok, st, _ = self.drive([("", ""), ("", ""), (GUARD_17500, ""), (GUARD_17500, "")])
        self.assertFalse(ok)
        self.assertEqual(self.guard_sessions, 1)
        self.assertEqual(sorted(st["ejections"]), ["12"])         # member 12's step is the first red one
        self.assertIn("attributed to #12", self.out)
        self.assertNotIn("#11", "\n".join(l for l in self.out.splitlines() if "attributed" in l))

    def test_failure_no_step_explains_goes_to_the_stack_not_to_a_member(self):
        out = "@@GROUP guards rc=1 n=3\n@@FAIL FAILED " + A + " - x\n@@STEP 0 b\n@@STEP 1 s1\n@@STEP 2 s2\n"
        self.assertEqual(SL.guard_culprits(out, [11, 12]), ({}, [A], []))

    def test_conftest_that_breaks_plugin_loading_is_collected_and_attributed(self):
        ok, st, _ = self.drive([("", ""), ("", ""), ("", CONF)],
                             files={"h11": "svc/x.py\n", "h12": f"{CONF}/conftest.py\n"})
        self.assertFalse(ok)
        self.assertEqual(sorted(st["ejections"]), ["12"])
        self.assertIn(f"collect:{CONF}", self.out)


class BaseRed(Stack, unittest.TestCase):
    def test_guard_red_on_the_base_ejects_nobody(self):
        ok, st, _ = self.drive([(A, ""), (A, ""), (A, "")])
        self.assertTrue(ok)
        self.assertNotIn("ejections", st)
        self.assertIn(f"already red on the stack base (not ejected): {A}", self.out)

    def test_only_the_new_failure_is_attributed_when_the_base_is_also_red(self):
        ok, st, _ = self.drive([(A, ""), (A, ""), (A + "\n" + B, "")])
        self.assertFalse(ok)
        self.assertEqual(sorted(st["ejections"]), ["12"])
        self.assertIn(f"already red on the stack base (not ejected): {A}", self.out)

    def test_culprits_from_markers(self):
        out = ("@@GROUP guards rc=1 n=9\n@@FAIL FAILED " + A + " - x\n@@FAIL FAILED " + B + " - y\n"
               "@@STEP 0 b\n@@SF " + A + "\n@@STEP 1 s1\n@@SF " + A + "\n@@STEP 2 s2\n@@SF " + A + "\n@@SF " + B + "\n")
        self.assertEqual(SL.guard_culprits(out, [11, 12]), ({12: [B]}, [], [A]))


class Infra(Stack, unittest.TestCase):
    def assertInfra(self, ok, st, why):
        self.assertEqual(ok, 4)                                   # exit 4 like precheck_unreachable, never a failure
        self.assertNotIn("ejections", st)
        self.assertNotIn("PRECHECK FAILED", self.out)

    def test_guard_timeout_rc_124_is_infra_not_an_ejection(self):
        with mock.patch.object(SL, "GUARD_TIMEOUT", 1):
            ok, st, _ = self.drive([("", ""), (A, "")], env={"SLEEP": "5"})
        self.assertInfra(ok, st, "timeout")

    def test_exhausted_budget_is_infra_and_runs_nothing(self):
        with mock.patch.object(SL, "GUARD_TIMEOUT", 0):
            ok, st, _ = self.drive([("", ""), (A, "")])
        self.assertInfra(ok, st, "budget")
        self.assertEqual(self.guard_sessions, 0)

    def test_missing_xdist_is_infra_not_a_serial_fallback(self):
        ok, st, _ = self.drive([("", ""), (A, "")], env={"MISSING": "xdist"})
        self.assertInfra(ok, st, "no-deps")
        self.assertEqual(self.guard_sessions, 0)

    def test_missing_guard_dependency_is_infra(self):
        ok, st, _ = self.drive([("", ""), (A, "")], env={"MISSING": "yaml"})
        self.assertInfra(ok, st, "no-deps")

    def test_too_many_failing_ids_is_infra(self):
        with mock.patch.object(SL, "GUARD_MAX_IDS", 0):
            ok, st, _ = self.drive([("", ""), (A, "")])
        self.assertInfra(ok, st, "too-many")


class Skips(Stack, unittest.TestCase):
    def test_no_repo_tests_dir_is_a_skip_not_a_failure(self):
        ok, st, _ = self.drive([("", ""), ("", "")], repo_tests=False)
        self.assertTrue(ok)
        self.assertIn("skipped no-repo-tests", self.out)

    def test_docs_only_stack_never_reaches_the_host(self):
        files = {11: {"docs/a.md"}}
        with mock.patch.object(SL, "ssh_run") as ssh, mock.patch.object(SL, "member_files", return_value=files), \
                mock.patch("builtins.print"):
            self.assertTrue(SL.run_guards({"prs": [{"pr": 11}]}))
        ssh.assert_not_called()

    def test_gate_runs_guards_once_after_short_check(self):
        st = {"id": "s", "branch": "stack/s", "short_check": True}
        with mock.patch.object(SL, "run_precheck", return_value=True), \
                mock.patch.object(SL, "run_guards", return_value=False) as rg:
            self.assertFalse(SL.gate_precheck(st))
        rg.assert_called_once_with(st)


class Evidence(Stack, unittest.TestCase):
    def test_failing_guard_keeps_its_log_and_prints_evid_then_the_failure_block(self):
        self.drive([("", ""), (A, "")])
        out = self.remote
        self.assertLess(out.index("@@EVID"), out.index("@@FBLK"))      # evidence first, logs already moved (#188)
        self.assertIn("@@FBLK ___ t1 ___", out)
        self.assertEqual(self.evidence, ["w.g1.log"])                   # the log was moved into $E, not removed

    def test_n_counts_the_test_files_not_a_hard_coded_one(self):
        self.drive([("", ""), (A, "")])
        self.assertIn("@@GROUP guards rc=1 n=4", self.remote)           # the 4 *_test.py files of the temp repo


if __name__ == "__main__":
    unittest.main()
