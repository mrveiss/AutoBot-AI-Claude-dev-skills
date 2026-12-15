"""stack-land guard pre-check (dev-skills #196): the repo_tests/ guards run ONCE per stack on its tip, a red guard is
attributed per member merge step, a guard red on the base ejects nobody, and timeout / budget / missing dependency are
INFRA (exit 4) verdicts. The remote script runs for real over a temp git repo with a fake `python` (no pytest runs)."""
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
    [ -n "${IMPORTSCOPE:-}" ] && [ "$a" = autobot-backend/agents ] && { echo "___ ERROR collecting $a/y_test.py ___"
      echo "E   ModuleNotFoundError: No module named 'bar'"; echo "ERROR $a/y_test.py - ModuleNotFoundError"; exit 2; }
    grep -qx "$a" CFAILS 2>/dev/null && { echo "ImportError while loading conftest in $a"; exit 2; }; done
  exit 0;; esac
want=""; for a in "$@"; do [ "$a" = repo_tests ] && { want=ALL; [ -n "${SLEEP:-}" ] && sleep "$SLEEP"; }; done
if [ "$want" = ALL ]; then [ -z "${CRASH:-}" ] || { echo "INTERNALERROR> boom"; exit 3; }
  [ -z "${IMPORTERR:-}" ] || { echo "=== ERRORS ==="; echo "___ ERROR collecting repo_tests/a_test.py ___"
    echo "E   ModuleNotFoundError: No module named 'foo'"
    echo "ERROR repo_tests/a_test.py - ModuleNotFoundError"; exit 2; }
else [ -z "${SCANSLEEP:-}" ] || sleep "$SCANSLEEP"; [ -z "${FLAKY:-}" ] || exit 0; fi
rc=0; out=""; [ -f FAILS ] && while read -r id; do [ -n "$id" ] || continue
  if [ "$want" = ALL ] || [[ " $* " == *" $id "* ]]; then out="$out$id"$'\n'; rc=1; fi; done <FAILS
if [ "$rc" -ne 0 ]; then echo "=== FAILURES ==="; while read -r id; do [ -n "$id" ] || continue
  echo "___ ${id##*::} ___"; echo "${id%%::*}:3: AssertionError"
  echo "E   ${MSG:-boom in docker-compose.yml}"; done <<<"$out"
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
        files = {"FAILS": fails + "\n", "CFAILS": cfails + "\n", f"{CONF}/conftest.py": "",
                 f"{CONF}/y_test.py": "", f"{CONF}/z_test.py": "",
                 "keep": str(i)}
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
    streak_path = None
    gh = None

    def drive(self, steps, env=None, files=None, repo_tests=True):
        env = env or {}
        self.gh = mock.Mock(return_value=(0, "[]", ""))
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
            prelude = (f'set -u\nR={d}/r; W={repo}; BT={d}/bt; V={d}/v; SLM_PY={d}/v/bin/python; '
                       'mkdir -p "$R"; cd "$W"; export PATH="$V/bin:$PATH"\n')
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
                    mock.patch.object(SL, "git", gitfake), mock.patch.object(SL, "gh_issue", self.gh), \
                    mock.patch.object(SL, "GUARD_STREAK", self.streak_path or Path(d) / "streak"), \
                    mock.patch("builtins.print") as pr:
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
    def test_compose_change_has_no_sibling_candidates_and_no_docs_skip_exists(self):
        self.assertEqual(SL.targeted_candidates(["docker-compose.yml"]), [])
        self.assertFalse(hasattr(SL, "guards_needed"))            # repo_tests guards docs too: no stack is exempt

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
        files = {"h11": "svc/x.py\n", "h12": "docker-compose.yml\n", "h13": "svc/y.py\n"}
        ok, st, _ = self.drive([("", ""), ("", ""), (GUARD_17500, ""), (GUARD_17500, "")], files=files)
        self.assertFalse(ok)
        self.assertEqual(self.guard_sessions, 1)
        self.assertEqual(sorted(st["ejections"]), ["12"])         # member 12's step is the first red one
        self.assertIn("attributed to #12", self.out)
        self.assertNotIn("#11", "\n".join(l for l in self.out.splitlines() if "attributed" in l))

    def test_failure_no_step_explains_goes_to_the_stack_not_to_a_member(self):
        out = "@@GROUP guards rc=1 n=3\n@@FAIL FAILED " + A + " - x\n@@STEP 0 b\n@@STEP 1 s1\n@@STEP 2 s2\n"
        self.assertEqual(SL.guard_culprits(out, [11, 12], {}, []), ({}, {}, [A], [], {}))

    def test_conftest_that_breaks_plugin_loading_is_collected_and_attributed(self):
        ok, st, _ = self.drive([("", ""), ("", ""), ("", CONF)],
                             files={"h11": "svc/x.py\n", "h12": f"{CONF}/conftest.py\n"})
        self.assertFalse(ok)
        self.assertEqual(sorted(st["ejections"]), ["12"])
        self.assertIn(f"collect:{CONF}", self.out)
        self.assertIn(f"@@GROUP collect:{CONF} rc=2 n=2", self.remote)    # n = the scope's test files, not a constant


class BaseRed(Stack, unittest.TestCase):
    def test_guard_red_on_the_base_ejects_nobody(self):
        ok, st, _ = self.drive([(A, ""), (A, ""), (A, "")])
        self.assertTrue(ok)
        self.assertNotIn("ejections", st)
        self.assertIn(f"already red on the stack base (not ejected): {A}", self.out)

    def test_only_the_new_failure_is_attributed_when_the_base_is_also_red(self):
        files = {"h11": "svc/x.py\n", "h12": "repo_tests/b_test.py\n"}
        ok, st, _ = self.drive([(A, ""), (A, ""), (A + "\n" + B, "")], files=files)
        self.assertFalse(ok)
        self.assertEqual(sorted(st["ejections"]), ["12"])
        self.assertIn(f"already red on the stack base (not ejected): {A}", self.out)

    def test_culprits_from_markers(self):
        out = ("@@GROUP guards rc=1 n=9\n@@FAIL FAILED " + A + " - x\n@@FAIL FAILED " + B + " - y\n"
               "@@STEP 0 b\n@@SF " + A + "\n@@STEP 1 s1\n@@SF " + A + "\n@@STEP 2 s2\n@@SF " + A + "\n@@SF " + B + "\n")
        files = {11: {"svc/x.py"}, 12: {"repo_tests/b_test.py"}}
        self.assertEqual(SL.guard_culprits(out, [11, 12], files, []), ({12: [B]}, {}, [], [A], {(12, B): True}))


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

    def test_too_many_failing_ids_is_infra(self):
        with mock.patch.object(SL, "GUARD_MAX_IDS", 0):
            ok, st, _ = self.drive([("", ""), (A, "")])
        self.assertInfra(ok, st, "too-many")


class Skips(Stack, unittest.TestCase):
    def test_no_repo_tests_dir_is_a_skip_not_a_failure(self):
        ok, st, _ = self.drive([("", ""), ("", "")], repo_tests=False)
        self.assertTrue(ok)
        self.assertIn("skipped no-repo-tests", self.out)

    def test_docs_only_stack_still_runs_the_guards(self):
        """repo_tests guards docs and markdown (user_docs_stay_consistent, documented_playbook_invocations, ...)."""
        ok, st, _ = self.drive([("", ""), ("", "")], files={"h11": "docs/a.md\nREADME.md\n"})
        self.assertTrue(ok)
        self.assertEqual(self.guard_sessions, 1)

    def test_docs_only_stack_failing_a_docs_guard_is_attributed(self):
        ok, st, _ = self.drive([("", ""), (A, "")], files={"h11": "docs/a.md\nrepo_tests/a_test.py\n"})
        self.assertFalse(ok)
        self.assertEqual(sorted(st["ejections"]), ["11"])

    def test_gate_runs_guards_once_after_short_check(self):
        st = {"id": "s", "branch": "stack/s", "short_check": True}
        with mock.patch.object(SL, "run_precheck", return_value=True), \
                mock.patch.object(SL, "run_guards", return_value=False) as rg:
            self.assertFalse(SL.gate_precheck(st))
        rg.assert_called_once_with(st)


class FailClosed(Stack, unittest.TestCase):
    def test_rc_3_with_no_parseable_ids_is_infra_never_green_apart_from_base(self):
        ok, st, _ = self.drive([(A, ""), (A, "")], env={"CRASH": "1"})   # the base is red too: still not "base-red"
        self.assertEqual(ok, 4)
        self.assertIn("guard-crash", self.out)
        self.assertNotIn("green apart", self.out)
        self.assertNotIn("ejections", st)

    def test_import_error_in_an_untouched_file_red_on_the_base_too_is_infra(self):
        base_red = ("repo_tests/a_test.py", "")
        ok, st, _ = self.drive([base_red, base_red, base_red], env={"IMPORTERR": "1"})
        self.assertEqual(ok, 4)
        self.assertIn("red on the stack base too", self.out)
        self.assertNotIn("ejections", st)

    def test_import_error_in_an_untouched_file_a_member_broke_is_attributed_to_that_member(self):
        files = {"h11": "svc/x.py\n", "h12": "svc/mod.py\n"}     # no member touches repo_tests/a_test.py itself
        ok, st, _ = self.drive([("", ""), ("", ""), ("repo_tests/a_test.py", "")], env={"IMPORTERR": "1"}, files=files)
        self.assertFalse(ok)
        self.assertEqual(sorted(st["ejections"]), ["12"])
        self.assertIn("attributed to #12", self.out)

    def test_import_error_in_a_collect_scope_log_is_read_too_and_base_red_is_infra(self):
        red = ("autobot-backend/agents/y_test.py", "")
        files = {"h11": "svc/x.py\n", "h12": f"{CONF}/conftest.py\n"}
        ok, st, _ = self.drive([red, red, red], env={"IMPORTSCOPE": "1"}, files=files)
        self.assertIn("@@IMPORTERR autobot-backend/agents/y_test.py | E   ModuleNotFoundError", self.remote)
        self.assertEqual(ok, 4)
        self.assertNotIn("ejections", st)

    def test_import_error_in_a_test_a_member_added_is_that_members_failure(self):
        files = {"h11": "svc/x.py\n", "h12": "repo_tests/a_test.py\n"}
        ok, st, _ = self.drive([("", ""), ("", ""), ("repo_tests/a_test.py", "")], env={"IMPORTERR": "1"}, files=files)
        self.assertFalse(ok)                                      # not exit 4: a failure, attributed by step
        self.assertEqual(sorted(st["ejections"]), ["12"])
        self.assertIn("@@IMPORTERR repo_tests/a_test.py | E   ModuleNotFoundError", self.remote)

    def test_scan_step_timeout_is_infra_so_an_unfinished_base_step_cannot_blame_a_member(self):
        with mock.patch.object(SL, "GUARD_SCAN_TIMEOUT", 1):
            ok, st, _ = self.drive([(A, ""), (A, ""), (A, "")], env={"SCANSLEEP": "5"})
        self.assertEqual(ok, 4)
        self.assertIn("scan-timeout", self.out)
        self.assertNotIn("ejections", st)

    def test_local_side_also_fails_closed_when_the_remote_names_no_unit(self):
        out = "@@GROUP guards rc=3 n=4\n@@PYTEST rc=3 seconds=1\n"
        with mock.patch.object(SL, "guard_remote", return_value=(0, out)), \
                mock.patch.object(SL, "member_files", return_value={11: {"a.py"}}), \
                mock.patch.object(SL, "guards_infra", side_effect=SystemExit(4)) as gi:
            with self.assertRaises(SystemExit):
                SL.run_guards({"prs": [{"pr": 11}], "tip": "t" * 40})
        self.assertIn("rc=3", gi.call_args.args[0])


class Attribution(Stack, unittest.TestCase):
    def test_two_members_breaking_the_same_guard_are_both_attributed(self):
        files = {"h11": "repo_tests/a_test.py\n", "h12": "svc/x.py\n", "h13": "repo_tests/a_test.py\n"}
        ok, st, _ = self.drive([("", ""), (A, ""), ("", ""), (A, "")], files=files)   # red, green, red again
        self.assertFalse(ok)
        self.assertEqual(sorted(st["ejections"]), ["11", "13"])
        self.assertNotIn("12", st["ejections"])

    def test_real_l4_message_naming_no_path_is_attributed_by_step_transition(self):
        msg = "empty when unset, with no stated reason: {'LLC_SECRET_MASTER_KEY'}"
        files = {"h11": "svc/y.py\n", "h12": "docker-compose.yml\n", "h13": "svc/z.py\n"}
        steps = [("", ""), ("", ""), (GUARD_17500, ""), (GUARD_17500, "")]
        ok, st, _ = self.drive(steps, env={"MSG": msg}, files=files)
        self.assertFalse(ok)
        self.assertEqual(sorted(st["ejections"]), ["12"])
        self.assertIn("attributed to #12 (its merge step turned it red)", self.out)
        self.assertIn("by step only", self.out)                   # no path named: the transition alone attributes

    def test_member_that_touches_nothing_the_failure_names_is_still_attributed(self):
        files = {"h11": "svc/y.py\n", "h12": "svc/x.py\n"}
        ok, st, _ = self.drive([("", ""), ("", ""), (A, "")], files=files)
        self.assertFalse(ok)
        self.assertEqual(sorted(st["ejections"]), ["12"])
        self.assertNotIn("@@COMBO", self.out)

    def test_inconsistent_scan_is_a_loud_combo_naming_candidates(self):
        # red at step 2, green at the tip step, red in the full run
        out = ("@@GROUP guards rc=1 n=3\n@@FAIL FAILED " + A + " - x\n@@STEP 0 b\n@@STEP 1 s1\n@@STEP 2 s2\n"
               "@@SF " + A + "\n@@STEP 3 s3\n")
        who, combo, whole, _, _ = SL.guard_culprits(out, [11, 12, 13], {}, [])
        self.assertEqual((who, combo, whole), ({}, {A: [11, 12]}, []))
        st = {"tip": "t" * 40}
        with mock.patch.object(SL, "eject_precheck"), mock.patch("builtins.print") as pr:
            self.assertFalse(SL.guard_report(st, {"fails": [], "fblk": []}, who, combo, whole, []))
        self.assertIn("@@COMBO", "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args))

    def test_flaky_failure_is_loud_and_ejects_nobody(self):
        ok, st, _ = self.drive([("", ""), ("", ""), (A, "")], env={"FLAKY": "1"})
        self.assertFalse(ok)
        self.assertIn(f"@@WHOLE {A} FLAKY OR ORDER-DEPENDENT, nobody ejected", self.out)
        self.assertEqual(sorted(st["ejections"]), ["stack"])


class InfraStreak(Stack, unittest.TestCase):
    def test_second_consecutive_infra_warns_and_files_one_issue_and_a_third_updates_it(self):
        with tempfile.TemporaryDirectory() as d:
            self.streak_path = Path(d) / "streak"
            args = dict(env={"MISSING": "xdist"})
            self.drive([("", ""), ("", "")], **args)
            self.assertEqual(json_count(self.streak_path), 1)
            self.assertNotIn("STREAK", self.out)
            self.gh.assert_not_called()                      # a single infra verdict files nothing
            self.drive([("", ""), ("", "")], **args)
            self.assertEqual(json_count(self.streak_path), 2)
            self.assertIn("issue filed", self.out)
            self.assertEqual(self.gh.call_args_list[-1].args[0], "create")
            self.assertEqual(self.gh.call_args_list[-1].args[2], SL.GUARD_ISSUE_TITLE)

    def test_existing_issue_is_commented_not_duplicated(self):
        listing = '[{"number": 7, "title": "%s"}, {"number": 8, "title": "other"}]' % SL.GUARD_ISSUE_TITLE
        with mock.patch.object(SL, "gh_issue", side_effect=[(0, listing, ""), (0, "url", "")]) as gh, \
                mock.patch.object(SL, "GUARD_STREAK", Path(tempfile.mkdtemp()) / "streak"):
            note = SL.file_infra_issue(3, "cause at /home/x/y")
        self.assertEqual(gh.call_args_list[1].args[:2], ("comment", "7"))
        self.assertNotIn("/home", gh.call_args_list[1].args[3])      # absolute paths are scrubbed
        self.assertIn("updated #7", note)

    def test_issue_body_is_scrubbed_of_ips_hosts_and_paths(self):
        cause = "ssh to sp-01.corp.example (10.1.2.3, fe80::1ff:fe23:4567, 2001:db8::7) failed in /home/x/y; sp-01 busy"
        with mock.patch.dict(os.environ, {"SIDE_TEST_HOST": "sp-01.corp.example"}), \
                mock.patch.object(SL, "gh_issue", side_effect=[(0, "[]", ""), (0, "url", "")]) as gh:
            SL.file_infra_issue(2, cause)
        body = gh.call_args_list[1].args[-1]
        for leaked in ("sp-01", "corp.example", "10.1.2.3", "fe80", "2001:db8", "/home"):
            self.assertNotIn(leaked, body)
        self.assertIn("<host>", body)
        self.assertIn("<ip>", body)

    def test_host_scrub_uses_word_boundaries_min_label_and_skips_the_short_name_of_an_ip(self):
        with mock.patch.dict(os.environ, {"SIDE_TEST_HOST": "sp-01.corp.example", "SIDE_TEST_USER": ""}):
            self.assertEqual(SL.scrub("sp-01 and sp-011 and xsp-01"), "<host> and sp-011 and xsp-01")
        with mock.patch.dict(os.environ, {"SIDE_TEST_HOST": "ab.example.net", "SIDE_TEST_USER": ""}):
            self.assertEqual(SL.scrub("ab stays, ab.example.net goes"), "ab stays, <host> goes")   # short label < 3
        with mock.patch.dict(os.environ, {"SIDE_TEST_HOST": "10.20.30.40", "SIDE_TEST_USER": ""}):
            self.assertEqual(SL.scrub("10 and 10.20.30.40"), "10 and <host>")    # no "10" short name from an IP

    def test_ipv6_scrub_keeps_clock_times_and_catches_real_addresses(self):
        with mock.patch.dict(os.environ, {"SIDE_TEST_HOST": "", "SIDE_TEST_USER": ""}):
            self.assertEqual(SL.scrub("at 12:34:56 and 1:2"), "at 12:34:56 and 1:2")
            for addr in ("fe80::1ff:fe23:4567", "2001:db8::7", "::1", "2001:db8:85a3:0:0:8a2e:370:7334"):
                self.assertEqual(SL.scrub(f"peer {addr} down"), "peer <ip> down")

    def test_user_is_scrubbed_in_the_user_at_host_form_and_alone(self):
        with mock.patch.dict(os.environ, {"SIDE_TEST_HOST": "sp-01.corp.example", "SIDE_TEST_USER": "deploy"}):
            self.assertEqual(SL.scrub("ssh deploy@sp-01.corp.example as deploy"), "ssh <user>@<host> as <user>")
            self.assertEqual(SL.scrub("deployment ok"), "deployment ok")           # whole word only

    def test_failed_listing_files_nothing_and_says_so_loudly(self):
        for listing in ((1, "", "HTTP 502 from the API"), (0, "not json", "")):
            with mock.patch.object(SL, "gh_issue", return_value=listing) as gh, \
                    mock.patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
                note = SL.file_infra_issue(2, "cause")
            self.assertEqual([c.args[0] for c in gh.call_args_list], ["list"])   # never a blind create / comment
            self.assertIn("NOT filed", note)
            self.assertIn("WARN GUARD INFRA ISSUE NOT FILED", err.getvalue())

    def test_a_judged_stack_resets_the_streak(self):
        with tempfile.TemporaryDirectory() as d:
            self.streak_path = Path(d) / "streak"
            self.drive([("", ""), ("", "")], env={"MISSING": "xdist"})
            self.assertTrue(self.streak_path.exists())
            self.drive([("", ""), ("", "")])                    # green
            self.assertFalse(self.streak_path.exists())


def json_count(path):
    import json
    return json.loads(path.read_text(encoding="utf-8"))["count"]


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
