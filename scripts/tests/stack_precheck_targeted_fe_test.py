"""stack-land targeted pre-check, frontend half (dev-skills #208): selection, verdicts, the remote shell with a
stubbed npm and vitest, the budget. ssh/gh are fakes; no real node, npm or network is used."""
import importlib.machinery, importlib.util, os, re, shutil, subprocess, sys, tempfile, textwrap, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_targeted_fe", "stack-land")
ENV = {"SIDE_TEST_HOST": "h", "SIDE_TEST_USER": "u", "SIDE_TEST_KEY": "k"}
APP = "autobot-frontend"


class Selection(unittest.TestCase):
    """FE_SCAN_PY, run exactly as the host runs it: `python3 -I -c <scan> ROOT CAP FILES BYTES changed...`."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        for rel, text in {
            "utils/a.ts": "export const a = 1\n",
            "widgets/index.ts": "export const w = 1\n",
            "x/by_relative.test.ts": "import { a } from '../utils/a'\n",
            "y/by_alias.spec.ts": "import { a } from '@/utils/a'\n",
            "y/by_mock.test.ts": "vi.mock('../utils/a', () => ({}))\n",
            "y/by_index.test.ts": "import { w } from '@/widgets'\n",
            "y/unrelated.test.ts": "import { z } from '../utils/zzz'\nimport 'vitest'\n",
            "test/e2e/skipped.test.ts": "import { a } from '@/utils/a'\n",
            "y/flow.e2e.test.ts": "import { a } from '@/utils/a'\n",
        }.items():
            (self.root / APP / "src" / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / APP / "src" / rel).write_text(text, encoding="utf-8")

    def scan(self, changed, cap=40, files=20000, nbytes=524288):
        argv = [sys.executable, "-I", "-c", SL.FE_SCAN_PY, APP, str(cap), str(files), str(nbytes), *changed]
        r = subprocess.run(argv, cwd=self.root, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.split(), r.stderr

    def test_a_changed_spec_is_selected_and_a_removed_one_is_not(self):
        got, _ = self.scan([f"{APP}/src/x/by_relative.test.ts", f"{APP}/src/x/gone.test.ts", "README.md"])
        self.assertEqual(got, [f"{APP}/src/x/by_relative.test.ts"])          # no module changed: nothing is scanned

    def test_specs_importing_a_changed_module_are_selected_by_every_import_form(self):
        got, _ = self.scan([f"{APP}/src/utils/a.ts"])
        self.assertEqual(got, [f"{APP}/src/x/by_relative.test.ts", f"{APP}/src/y/by_alias.spec.ts",
                               f"{APP}/src/y/by_mock.test.ts"])              # relative, `@/`, vi.mock; never e2e
        self.assertNotIn(f"{APP}/src/y/unrelated.test.ts", got)

    def test_a_directory_import_resolves_to_its_index(self):
        got, _ = self.scan([f"{APP}/src/widgets/index.ts"])
        self.assertEqual(got, [f"{APP}/src/y/by_index.test.ts"])

    def test_changed_spec_and_importer_are_listed_once_changed_first(self):
        got, _ = self.scan([f"{APP}/src/utils/a.ts", f"{APP}/src/y/by_mock.test.ts"])
        self.assertEqual(got[0], f"{APP}/src/y/by_mock.test.ts")
        self.assertEqual(len(got), len(set(got)))

    def test_the_cap_is_cap_plus_one_so_an_excess_is_visible(self):
        got, _ = self.scan([f"{APP}/src/utils/a.ts"], cap=2)
        self.assertEqual(len(got), 3)

    def test_the_scan_is_bounded_by_spec_count_and_says_so(self):
        got, err = self.scan([f"{APP}/src/utils/a.ts"], files=1)
        self.assertLessEqual(len(got), 1)
        self.assertIn("@@WARN fe-scan stopped after 1 specs", err)

    def test_the_read_per_spec_is_bounded(self):
        got, _ = self.scan([f"{APP}/src/utils/a.ts"], nbytes=3)             # the import is past the first 3 bytes
        self.assertEqual(got, [])

    def test_only_paths_under_the_frontend_package_are_frontend_changes(self):
        self.assertEqual(SL.fe_changed_files([f"{APP}/src/a.ts", "autobot-backend/a.py", f"{APP}x/b.ts"]),
                         [f"{APP}/src/a.ts"])


class Verdict(unittest.TestCase):
    PASS = "@@FSEL 2\n@@VITEST rc=0 n=2\n"

    def test_a_vitest_only_pass(self):
        self.assertEqual(SL.targeted_verdict(self.PASS), ("pass", []))

    def test_a_failing_spec_is_named_file_and_test(self):
        out = ("@@VITEST rc=1 n=2\n@@VFAIL src/a/b.test.ts > Suite > does the thing\n"
               "@@VFAIL src/c.spec.ts > other\n")
        self.assertEqual(SL.targeted_verdict(out)[0],
                         "fail src/a/b.test.ts > Suite > does the thing; src/c.spec.ts > other")

    def test_pytest_and_vitest_failures_are_both_named(self):
        out = ("@@PYTEST rc=1 seconds=1\n@@FAIL FAILED a/x_test.py::t - boom\n"
               "@@VITEST rc=1 n=1\n@@VFAIL src/a.test.ts > t\n")
        self.assertEqual(SL.targeted_verdict(out)[0], "fail a/x_test.py::t; src/a.test.ts > t")

    def test_a_vitest_failure_with_a_passing_pytest_names_only_vitest(self):
        out = "@@PYTEST rc=0 seconds=1\n@@VITEST rc=1 n=1\n@@VFAIL src/a.test.ts > t\n"
        self.assertEqual(SL.targeted_verdict(out)[0], "fail src/a.test.ts > t")

    def test_a_vitest_run_without_a_named_test_is_named_by_its_rc(self):
        self.assertEqual(SL.targeted_verdict("@@VITEST rc=124 n=2\n")[0], "fail vitest timeout")
        self.assertEqual(SL.targeted_verdict("@@VITEST rc=1 n=2\n")[0], "fail vitest rc=1")

    def test_an_unavailable_toolchain_is_fe_unavailable_never_no_tests(self):
        out = "@@FSEL 2\n@@FESKIP fe-unavailable\n@@WARN fe-unavailable: npm ci rc=1: boom\n"
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertNotIn("no-tests", SL.targeted_verdict(out)[0])

    def test_a_passing_pytest_does_not_hide_an_unavailable_frontend(self):
        out = "@@PYTEST rc=0 seconds=1\n@@FESKIP fe-unavailable\n"
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")

    def test_a_failure_wins_over_an_unavailable_frontend(self):
        out = "@@PYTEST rc=1 seconds=1\n@@FAIL FAILED a/x_test.py::t - boom\n@@FESKIP fe-unavailable\n"
        self.assertEqual(SL.targeted_verdict(out)[0], "fail a/x_test.py::t")

    def test_python_only_verdicts_are_unchanged(self):
        self.assertEqual(SL.targeted_verdict("@@PYTEST rc=0 seconds=1\n")[0], "pass")
        self.assertEqual(SL.targeted_verdict("@@PYTEST rc=124 seconds=1\n")[0], "fail timeout")
        self.assertEqual(SL.targeted_verdict("@@SEL 0\n")[0], "skipped no-result")


class Wiring(unittest.TestCase):
    def one(self, files, out):
        SL.EJECTIONS.clear()
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "pr_changed_files", return_value=files), \
                mock.patch.object(SL, "pr_merge_info", return_value=("m" * 40, "h" * 40, "")), \
                mock.patch.object(SL, "ssh_run", return_value=(0, out)) as ssh, mock.patch("builtins.print"):
            return SL.targeted_one(5), ssh

    def test_a_frontend_only_pr_reaches_the_host_because_only_the_host_can_say_no_specs(self):
        v, ssh = self.one([f"{APP}/src/a.vue"], "@@SKIP no-tests\n")        # only the HOST may decide there is none
        self.assertEqual(v, "skipped no-tests")
        ssh.assert_called_once()
        self.assertIn("FESCANPY", ssh.call_args.args[0])

    def test_a_pr_with_no_python_and_no_frontend_file_never_reaches_the_host(self):
        v, ssh = self.one(["docs/a.md"], "")
        self.assertEqual(v, "skipped no-tests")
        ssh.assert_not_called()

    def test_a_failing_vitest_file_is_ejected_with_its_failure_block_and_log(self):
        out = ("@@FSEL 1\n@@VITEST rc=1 n=1\n@@VFAIL src/a.test.ts > t\n@@FBLK FAIL  src/a.test.ts > t\n"
               "@@FBLK AssertionError: expected 1 to be 2\n@@EVID /r/evidence/targeted-5-x\n")
        v, _ = self.one([f"{APP}/src/a.test.ts"], out)
        self.assertEqual(v, "fail src/a.test.ts > t")
        rec = SL.EJECTIONS[5]
        self.assertEqual(rec["verdict"], v)
        self.assertEqual(rec["block"][1], "AssertionError: expected 1 to be 2")
        self.assertEqual(rec["evidence"], "/r/evidence/targeted-5-x")

    def test_a_frontend_fail_makes_the_precheck_exit_nonzero(self):
        with mock.patch.object(SL, "targeted_run", return_value={5: "fail src/a.test.ts > t"}):
            self.assertEqual(SL.cmd_precheck_targeted([5]), 3)
        with mock.patch.object(SL, "targeted_run", return_value={5: "skipped fe-unavailable"}):
            self.assertEqual(SL.cmd_precheck_targeted([5]), 0)

    def test_the_script_is_valid_bash_with_and_without_the_frontend_half(self):
        for fe in ((), (f"{APP}/src/a.ts", "it's.test.ts")):
            s = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40, fe)
            r = subprocess.run(["bash", "-n"], input=s, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual("FESCANPY" in s, bool(fe))
            self.assertEqual("fe_run" in s, bool(fe))

    def test_a_python_only_script_has_no_frontend_part_and_keeps_its_no_tests_check(self):
        s = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40)
        for absent in ("npm ci", "vitest", "fenm", "FSEL"):
            self.assertNotIn(absent, s)
        self.assertIn('@@SKIP no-tests', s)

    def test_a_frontend_only_run_prints_no_pytest_line(self):
        s = SL.targeted_script(7, [], "t", "m" * 40, "h" * 40, (f"{APP}/src/a.ts",))
        self.assertIn('[ "${#SEL[@]}" -gt 0 ] && echo "@@PYTEST', s)
        self.assertIn("rm -rf", s[s.index("cleanup()"):s.index("trap cleanup")])
        self.assertIn('node_modules', s[s.index("cleanup()"):s.index("trap cleanup")])


class Budget(unittest.TestCase):
    def test_the_npm_ci_budget_is_counted_in_the_ssh_slack(self):
        self.assertEqual(SL.TARGETED_SSH_SLACK,
                         SL.TARGETED_SSH_BASE + SL.NODE_BUILD_TIMEOUT + SL.TARGETED_FE_INSTALL_TIMEOUT)
        self.assertLessEqual(SL.VENV_BUILD_TIMEOUT + SL.NODE_BUILD_TIMEOUT + SL.TARGETED_FE_INSTALL_TIMEOUT
                             + SL.TARGETED_OVERHEAD + SL.TARGETED_SSH_MARGIN, SL.TARGETED_SSH_SLACK)
        SL.check_targeted_budget()

    def test_a_cold_npm_ci_longer_than_the_slack_allows_is_refused_per_run(self):
        with mock.patch.object(SL, "TARGETED_FE_INSTALL_TIMEOUT", SL.TARGETED_FE_INSTALL_TIMEOUT + 1000), \
                self.assertRaises(SystemExit) as e:
            SL.check_targeted_budget()
        self.assertEqual(e.exception.code, 2)

    def test_the_npm_ci_kill_grace_is_in_the_overhead(self):
        floor = (2 * SL.TARGETED_FETCH_TIMEOUT
                 + (SL.VENV_STEPS + SL.NODE_VENV_STEPS + SL.TARGETED_FE_STEPS) * SL.VENV_KILL_GRACE)
        self.assertGreaterEqual(SL.TARGETED_OVERHEAD, floor)

    def test_the_budgets_are_in_the_shell(self):
        s = SL.targeted_fe_script()
        self.assertIn(f"b=$(({SL.TARGETED_FE_INSTALL_TIMEOUT}-(SECONDS-FB)))", s)
        self.assertIn(f"B=$(({SL.TARGETED_TIMEOUT}-(SECONDS-S)))", s)
        self.assertIn(f"timeout -k {SL.VENV_KILL_GRACE}", s)
        self.assertIsNone(re.search(r"@[A-Z0-9]+@", s))              # every placeholder was filled


@unittest.skipUnless(shutil.which("flock") and shutil.which("ionice"), "needs flock and ionice")
class Shell(unittest.TestCase):
    """The frontend shell functions run for real in a temp dir; npm and vitest are stubs. `npm ci` makes
    node_modules/.bin/vitest, which prints $STUB_OUT and exits $STUB_RC; every npm call is appended to calls.log."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        for sub in ("bin", "R", "W/autobot-frontend"):
            (self.d / sub).mkdir(parents=True)
        (self.d / "W/autobot-frontend/package-lock.json").write_text("{}\n", encoding="utf-8")
        self.stub("node", 'echo v22.20.0')
        self.stub("npm", textwrap.dedent(f"""\
            echo "$*" >> {self.d}/calls.log
            [ "${{NPM_RC:-0}}" = 0 ] || {{ echo "npm ERR! boom" >&2; exit "$NPM_RC"; }}
            [ -z "${{NPM_SLEEP:-}}" ] || exec sleep "$NPM_SLEEP"
            mkdir -p node_modules/.bin
            printf '#!/bin/sh\\necho "$@" >> {self.d}/vitest_args.log\\ncat "$STUB_OUT"\\nexit "$STUB_RC"\\n' \\
              > node_modules/.bin/vitest
            chmod +x node_modules/.bin/vitest
            """))

    def stub(self, name, body):
        p = self.d / "bin" / name
        p.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8")
        p.chmod(0o755)

    def run_fe(self, vitest_out="", rc=0, files=("autobot-frontend/src/a.test.ts",), path=None, **env):
        (self.d / "out.txt").write_text(vitest_out, encoding="utf-8")
        fsel = " ".join(files)
        prog = (f'set -u; R={self.d}/R; W={self.d}/W; E=$R/evidence/t; S=$SECONDS; cd "$W"; FSEL=({fsel})\n'
                + SL.targeted_fe_script() + 'fe_run; echo "EXIT=$?"\n')
        e = {"PATH": path or f"{self.d}/bin:{os.environ['PATH']}", "STUB_OUT": str(self.d / "out.txt"),
             "STUB_RC": str(rc), "HOME": str(self.d), **env}
        r = subprocess.run([shutil.which("bash"), "-c", prog], capture_output=True, text=True, env=e)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout + r.stderr

    def test_a_green_run_is_pass_and_runs_vitest_in_the_app_with_ci_flags(self):
        out = self.run_fe(" Test Files  1 passed (1)\n")
        self.assertEqual(SL.targeted_verdict(out)[0], "pass")
        args = (self.d / "vitest_args.log").read_text(encoding="utf-8")
        self.assertIn("run --passWithNoTests", args)
        self.assertIn(f"--maxWorkers={SL.TARGETED_FE_WORKERS} src/a.test.ts", args)     # relative to the app
        self.assertIn("ci --no-audit --no-fund", (self.d / "calls.log").read_text(encoding="utf-8"))

    def test_a_red_run_names_file_and_test_once_and_keeps_the_log(self):
        text = (" FAIL  src/a.test.ts > Suite > works\nAssertionError: expected 1 to be 2\n"
                " FAIL  src/b.test.ts [ src/b.test.ts ]\nError: cannot load\n"
                "Failed Tests 1\n FAIL  src/a.test.ts > Suite > works\nAssertionError: expected 1 to be 2\n")
        out = self.run_fe(text, rc=1)
        v = SL.targeted_verdict(out)[0]
        self.assertEqual(v, "fail src/a.test.ts > Suite > works; src/b.test.ts")      # deduplicated, `[ file ]` cut
        self.assertEqual(out.count("@@VFAIL src/a.test.ts > Suite > works"), 1)
        self.assertIn("@@FBLK AssertionError: expected 1 to be 2", out)
        self.assertTrue((self.d / "R/evidence/t/vitest.out").is_file())

    def test_ansi_colour_in_a_fail_line_does_not_hide_it(self):
        out = self.run_fe("\x1b[41m\x1b[1m FAIL \x1b[22m\x1b[49m src/a.test.ts > t\n", rc=1)
        self.assertEqual(SL.targeted_verdict(out)[0], "fail src/a.test.ts > t")

    def test_the_cache_is_built_once_and_reused_by_lockfile_hash(self):
        self.run_fe()
        self.run_fe()
        self.assertEqual((self.d / "calls.log").read_text(encoding="utf-8").count("ci"), 1)
        (self.d / "W/autobot-frontend/package-lock.json").write_text('{"changed": 1}\n', encoding="utf-8")
        self.run_fe()
        self.assertEqual((self.d / "calls.log").read_text(encoding="utf-8").count("ci"), 2)
        self.assertEqual(len(list((self.d / "R/fenm").glob("*/.complete"))), 2)

    def test_the_run_gets_its_own_copy_so_vitest_never_writes_into_the_cache(self):
        self.run_fe()
        cached = next((self.d / "R/fenm").glob("*/node_modules"))
        mine = self.d / "W/autobot-frontend/node_modules"
        self.assertTrue(mine.is_dir() and not mine.is_symlink())
        (mine / "scratch").write_text("x", encoding="utf-8")
        self.assertFalse((cached / "scratch").exists())

    def test_no_node_is_fe_unavailable_never_no_tests(self):
        (self.d / "bin" / "node").unlink()
        sysbin = self.d / "sys"
        sysbin.mkdir()
        for tool in ("sed", "awk", "grep", "tail", "cut", "sha256sum", "mkdir", "find", "ls", "touch", "rm", "flock",
                     "cat", "cp", "mv", "timeout", "nice", "ionice", "dirname", "tr", "head"):
            if shutil.which(tool):
                (sysbin / tool).symlink_to(shutil.which(tool))
        out = self.run_fe(path=f"{self.d / 'bin'}:{sysbin}")
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertIn("node or npm is not on PATH", out)
        self.assertNotIn("no-tests", out)

    def test_a_failing_npm_ci_is_fe_unavailable_and_not_retried_at_once(self):
        out = self.run_fe(NPM_RC="1")
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertIn("npm ci rc=1: npm ERR! boom", out)
        self.assertEqual(list((self.d / "R/fenm").glob("*/.complete")), [])
        self.assertEqual(len(list((self.d / "R/fenm").glob("*.failed"))), 1)
        again = self.run_fe(NPM_RC="1")
        self.assertIn("failed under", again)
        self.assertEqual((self.d / "calls.log").read_text(encoding="utf-8").count("ci"), 1)

    def test_an_npm_ci_over_its_own_budget_is_killed_and_is_fe_unavailable(self):
        with mock.patch.object(SL, "TARGETED_FE_INSTALL_TIMEOUT", 1), mock.patch.object(SL, "VENV_KILL_GRACE", 1):
            out = self.run_fe(NPM_SLEEP="30")
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertIn("npm ci rc=", out)
        self.assertEqual(list((self.d / "R/fenm").glob("*/.complete")), [])

    def test_a_vitest_run_with_no_budget_left_is_a_timeout_not_a_pass(self):
        with mock.patch.object(SL, "TARGETED_TIMEOUT", 1):
            fe = SL.targeted_fe_script()
        (self.d / "out.txt").write_text("", encoding="utf-8")
        script = (f'set -u; R={self.d}/R; W={self.d}/W; E=$R/evidence/t; S=$((SECONDS-100000)); '
                  f'cd "$W"; FSEL=(autobot-frontend/src/a.test.ts)\n'
                  + fe + 'fe_run\n')
        e = {"PATH": f"{self.d}/bin:{os.environ['PATH']}", "STUB_OUT": str(self.d / "out.txt"), "STUB_RC": "0",
             "HOME": str(self.d)}
        out = subprocess.run([shutil.which("bash"), "-c", script], capture_output=True, text=True, env=e).stdout
        self.assertIn("@@VITEST rc=124", out)
        self.assertEqual(SL.targeted_verdict(out)[0], "fail vitest timeout")

    def test_the_gc_keeps_the_newest_caches_and_never_the_one_in_use(self):
        keep = SL.TARGETED_FE_KEEP
        for i in range(keep + 2):
            c = self.d / "R/fenm" / f"old{i}"
            (c / "node_modules/.bin").mkdir(parents=True)
            os.utime(c, (1000 + i, 1000 + i))
        self.run_fe()
        left = sorted(p.name for p in (self.d / "R/fenm").iterdir() if p.is_dir())
        self.assertEqual(len(left), keep)
        self.assertNotIn("old0", left)
        self.assertTrue(any(not n.startswith("old") for n in left))     # the one just built


if __name__ == "__main__":
    unittest.main()
