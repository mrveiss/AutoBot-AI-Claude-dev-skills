"""stack-land targeted pre-check, frontend half (dev-skills #208): selection, verdicts, the remote shell with a
stubbed npm and vitest, the budget. ssh/gh are fakes; no real node, npm or network is used."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, os, re, shutil, subprocess, sys, tempfile, textwrap
import time, unittest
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
            "utils/b.ts": "export const b = 1\n",
            "z/by_js.test.ts": "import { b } from '../utils/b.js'\n",
            "z/by_gone.test.ts": "import { g } from '../utils/gone'\n",
            "z/ui.playwright.spec.ts": "import { b } from '@/utils/b'\n",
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

    def test_an_empty_selection_prints_nothing_not_an_empty_line(self):
        argv = [sys.executable, "-I", "-c", SL.FE_SCAN_PY, APP, "40", "20000", "524288", f"{APP}/src/utils/none.ts"]
        self.assertEqual(subprocess.run(argv, cwd=self.root, capture_output=True, text=True).stdout, "")

    def test_a_js_suffixed_import_resolves_to_the_ts_module(self):
        got, _ = self.scan([f"{APP}/src/utils/b.ts"])
        self.assertEqual(got, [f"{APP}/src/z/by_js.test.ts"])                 # never the playwright spec

    def test_a_removed_or_renamed_module_selects_the_specs_that_still_import_it(self):
        got, _ = self.scan([f"{APP}/src/utils/gone.ts"])                      # not on disk: removed in the PR
        self.assertEqual(got, [f"{APP}/src/z/by_gone.test.ts"])

    def test_scripts_are_selected_like_src_and_playwright_specs_are_not_specs(self):
        (self.root / APP / "scripts").mkdir()
        (self.root / APP / "scripts/tool.ts").write_text("export const t = 1\n", encoding="utf-8")
        (self.root / APP / "scripts/tool.test.ts").write_text("import { t } from './tool'\n", encoding="utf-8")
        got, _ = self.scan([f"{APP}/scripts/tool.ts", f"{APP}/src/z/ui.playwright.spec.ts"])
        self.assertEqual(got, [f"{APP}/scripts/tool.test.ts"])

    def test_directories_vitest_excludes_are_not_scanned(self):
        for top in ("node_modules/pkg", ".worktrees/wt"):
            (self.root / APP / "src" / top).mkdir(parents=True)
            (self.root / APP / "src" / top / "x.test.ts").write_text("import '@/utils/b'\n", encoding="utf-8")
        got, _ = self.scan([f"{APP}/src/utils/b.ts"])
        self.assertEqual(got, [f"{APP}/src/z/by_js.test.ts"])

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
        self.assertEqual(SL.targeted_verdict("@@VITEST rc=124 n=2\n")[0], f"inconclusive: timed out after {SL.TARGETED_TIMEOUT}s")
        self.assertEqual(SL.targeted_verdict("@@VITEST rc=1 n=2\n")[0], "fail vitest rc=1")

    def test_an_unavailable_toolchain_is_fe_unavailable_never_no_tests(self):
        out = "@@FSEL 2\n@@HALFSKIP fe-unavailable\n@@WARN fe-unavailable: npm ci rc=1: boom\n"
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertNotIn("no-tests", SL.targeted_verdict(out)[0])

    def test_a_passing_pytest_does_not_hide_an_unavailable_frontend(self):
        out = "@@PYTEST rc=0 seconds=1\n@@HALFSKIP fe-unavailable\n"
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")

    def test_a_failure_wins_over_an_unavailable_frontend(self):
        out = "@@PYTEST rc=1 seconds=1\n@@FAIL FAILED a/x_test.py::t - boom\n@@HALFSKIP fe-unavailable\n"
        self.assertEqual(SL.targeted_verdict(out)[0], "fail a/x_test.py::t")

    def test_python_only_verdicts_are_unchanged(self):
        self.assertEqual(SL.targeted_verdict("@@PYTEST rc=0 seconds=1\n")[0], "pass")
        self.assertEqual(SL.targeted_verdict("@@PYTEST rc=124 seconds=1\n")[0], f"inconclusive: timed out after {SL.TARGETED_TIMEOUT}s")
        self.assertEqual(SL.targeted_verdict("@@SEL 0\n")[0], "skipped no-result")


class Wiring(unittest.TestCase):
    def one(self, files, out, refs=([], "")):
        SL.EJECTIONS.clear()
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "pr_changed_files", return_value=files), \
                mock.patch.object(SL, "pr_merge_info", return_value=("m" * 40, "h" * 40, "")), \
                mock.patch.object(SL, "path_ref_refs", return_value=refs), \
                mock.patch.object(SL, "ssh_run", return_value=(0, out)) as ssh, mock.patch("builtins.print"):
            return SL.targeted_one(5), ssh

    def test_a_frontend_only_pr_reaches_the_host_because_only_the_host_can_say_no_specs(self):
        v, ssh = self.one([f"{APP}/src/a.vue"], "@@SKIP no-tests\n")        # only the HOST may decide there is none
        self.assertEqual(v, "skipped no-tests")
        ssh.assert_called_once()
        self.assertIn("FESCANPY", ssh.call_args.args[0])

    def test_a_pr_with_nothing_a_test_could_name_never_reaches_the_host(self):
        v, ssh = self.one([], "")
        self.assertEqual(v, "skipped no-tests")
        ssh.assert_not_called()

    def test_a_doc_only_pr_no_test_names_never_reaches_the_host(self):                    # #238
        v, ssh = self.one(["docs/a.md"], "")
        self.assertEqual(v, "skipped no-tests")
        ssh.assert_not_called()

    def test_a_doc_only_pr_a_test_names_reaches_the_host_with_that_test(self):
        hit = [("repo_tests/x_test.py", "repo_tests/x_test.py names a.md")]
        v, ssh = self.one(["docs/a.md"], "@@SKIP no-tests\n", refs=(hit, ""))
        self.assertEqual(v, "skipped no-tests")
        ssh.assert_called_once()
        self.assertIn("REFT=(repo_tests/x_test.py)", ssh.call_args.args[0])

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
        self.assertEqual(SL.TARGETED_SSH_SLACK, SL.TARGETED_SSH_BASE + SL.NODE_BUILD_TIMEOUT
                         + SL.TARGETED_FE_NODE_TIMEOUT + SL.TARGETED_FE_EXTRACT_TIMEOUT
                         + SL.TARGETED_FE_INSTALL_TIMEOUT + SL.TARGETED_FE_TIMEOUT + 2 * SL.SERVICES_TIMEOUT)
        self.assertLessEqual(SL.VENV_BUILD_TIMEOUT + SL.NODE_BUILD_TIMEOUT + SL.TARGETED_FE_NODE_TIMEOUT
                             + SL.TARGETED_FE_EXTRACT_TIMEOUT + SL.TARGETED_FE_INSTALL_TIMEOUT
                             + SL.TARGETED_FE_TIMEOUT + SL.TARGETED_OVERHEAD + 2 * SL.SERVICES_TIMEOUT
                             + SL.TARGETED_SSH_MARGIN,
                             SL.TARGETED_SSH_SLACK)
        self.assertEqual(SL.TARGETED_FE_STEPS, 4)                                  # node, tar, npm ci, vitest graces
        SL.check_targeted_budget()

    def test_a_cold_npm_ci_longer_than_the_slack_allows_is_refused_per_run(self):
        with mock.patch.object(SL, "TARGETED_FE_INSTALL_TIMEOUT", SL.TARGETED_FE_INSTALL_TIMEOUT + 1000), \
                self.assertRaises(SystemExit) as e:
            SL.check_targeted_budget()
        self.assertEqual(e.exception.code, 2)

    def test_a_long_vitest_budget_longer_than_the_slack_allows_is_refused_per_run(self):
        with mock.patch.object(SL, "TARGETED_FE_TIMEOUT", SL.TARGETED_FE_TIMEOUT + 1000), \
                self.assertRaises(SystemExit) as e:
            SL.check_targeted_budget()
        self.assertEqual(e.exception.code, 2)

    def test_the_npm_ci_kill_grace_is_in_the_overhead(self):
        floor = (2 * SL.TARGETED_FETCH_TIMEOUT
                 + (SL.VENV_STEPS + SL.NODE_VENV_STEPS + SL.TARGETED_FE_STEPS) * SL.VENV_KILL_GRACE)
        self.assertGreaterEqual(SL.TARGETED_OVERHEAD, floor)

    def test_the_budgets_are_in_the_shell(self):
        s = SL.targeted_fe_script()
        self.assertIn("$((FBUD-(SECONDS-FB)))", s)
        self.assertIn(f"FBUD={SL.TARGETED_FE_INSTALL_TIMEOUT}", s)
        self.assertIn(f"FBUD={SL.TARGETED_FE_NODE_TIMEOUT}", s)
        self.assertIn(f"FBUD={SL.TARGETED_FE_EXTRACT_TIMEOUT}", s)
        self.assertIn(f"B=$(({SL.TARGETED_FE_TIMEOUT}-(SECONDS-FV)))", s)        # vitest's own clock, not pytest's
        self.assertIn(f"timeout -k {SL.VENV_KILL_GRACE}", s)
        self.assertIsNone(re.search(r"@[A-Z0-9]+@", s))              # every placeholder was filled


GREEN = " Test Files  1 passed (1)\n      Tests  3 passed (3)\n"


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
        (self.d / "W/autobot-frontend/package.json").write_text("{}\n", encoding="utf-8")
        self.pkg("node", f'echo "${{NODE_REPORT:-v{SL.FE_NODE_VERSION}}}"')
        self.pkg("npm", textwrap.dedent(f"""\
            [ "$1" = "-v" ] && {{ echo "${{NPM_VER:-10.9.0}}"; exit 0; }}
            echo "$*" >> {self.d}/calls.log
            [ -z "${{FD_PROBE:-}}" ] || ls -l /proc/$$/fd > {self.d}/fds.txt
            [ -z "${{NPM_DELAY:-}}" ] || sleep "$NPM_DELAY"
            [ "${{NPM_RC:-0}}" = 0 ] || {{ echo "${{NPM_MSG:-npm ERR! boom}}" >&2; exit "$NPM_RC"; }}
            [ -z "${{NPM_SLEEP:-}}" ] || exec sleep "$NPM_SLEEP"
            mkdir -p node_modules/.bin node_modules/.vite/deps
            echo cached > node_modules/.vite/deps/meta.json
            V=node_modules/.bin/vitest
            printf '#!/bin/sh\\necho "$@" >> {self.d}/vitest_args.log\\n' > $V
            printf '[ -z "${{FD_PROBE:-}}" ] || ls -l /proc/$$/fd > {self.d}/fds_vitest.txt\\n' >> $V
            printf 'cat "$STUB_OUT"\\nexit "$STUB_RC"\\n' >> $V
            chmod +x $V
            """))
        self.stub("curl", textwrap.dedent(f"""\
            echo "$*" >> {self.d}/curl.log
            [ -z "${{FD_PROBE:-}}" ] || ls -l /proc/$$/fd > {self.d}/fds_curl.txt
            while [ $# -gt 0 ]; do [ "$1" = -o ] && {{ out="$2"; shift; }}; shift; done
            [ -z "${{CURL_SLEEP:-}}" ] || exec sleep "$CURL_SLEEP"
            [ -z "${{CURL_DELAY:-}}" ] || sleep "$CURL_DELAY"
            cp {self.d}/node.tar.xz "$out"
            """))
        self.stub("tar", f'echo "$*" >> {self.d}/tar.log; '
                         f'[ -z "${{FD_PROBE:-}}" ] || ls -l /proc/$$/fd > {self.d}/fds_tar.txt; '
                         f'[ -z "${{TAR_DELAY:-}}" ] || sleep "$TAR_DELAY"; '
                         f'exec {shutil.which("tar")} "$@"')
        self.sha = self.tarball()
        patcher = mock.patch.object(SL, "FE_NODE_SUMS", {"x64": self.sha, "arm64": self.sha})
        patcher.start()
        self.addCleanup(patcher.stop)

    def pkg(self, name, body):
        """A file of the fake node release tarball: node-v<ver>-linux-<arch>/bin/<name>."""
        p = self.d / "pkg" / f"node-v{SL.FE_NODE_VERSION}-linux-x64" / "bin" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8")
        p.chmod(0o755)

    def tarball(self):
        """Pack the fake release as node.tar.xz and return its sha256 (what the pin must be for it to be used)."""
        subprocess.run(["tar", "-cJf", str(self.d / "node.tar.xz"), "-C", str(self.d / "pkg"),
                        f"node-v{SL.FE_NODE_VERSION}-linux-x64"], check=True)
        out = subprocess.run(["sha256sum", str(self.d / "node.tar.xz")], capture_output=True, text=True, check=True)
        return out.stdout.split()[0]

    def stub(self, name, body):
        p = self.d / "bin" / name
        p.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8")
        p.chmod(0o755)

    def run_fe(self, vitest_out=GREEN, rc=0, files=("autobot-frontend/src/a.test.ts",), path=None, **env):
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
        out = self.run_fe()
        self.assertEqual(SL.targeted_verdict(out)[0], "pass")
        args = (self.d / "vitest_args.log").read_text(encoding="utf-8")
        self.assertNotIn("passWithNoTests", args)
        self.assertIn(f"run --maxWorkers={SL.TARGETED_FE_WORKERS} src/a.test.ts", args)     # relative to the app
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

    def test_the_run_gets_its_own_copy_and_cannot_write_into_the_cache_in_place(self):
        self.run_fe()
        cached = next((self.d / "R/fenm").glob("*/node_modules"))
        mine = self.d / "W/autobot-frontend/node_modules"
        self.assertTrue(mine.is_dir() and not mine.is_symlink())
        (mine / "scratch").write_text("x", encoding="utf-8")                   # a NEW file is the run's own
        self.assertFalse((cached / "scratch").exists())
        existing = mine / ".bin" / "vitest"                                     # hardlinked to the cache's inode
        self.assertEqual(existing.stat().st_ino, (cached / ".bin" / "vitest").stat().st_ino)
        if os.geteuid() != 0:                                                   # root ignores file modes
            with self.assertRaises(PermissionError):
                with open(existing, "a", encoding="utf-8") as fh:
                    fh.write("# corrupted")

    def test_the_cache_key_covers_package_json_npm_and_the_lockfile(self):
        self.run_fe()
        (self.d / "W/autobot-frontend/package.json").write_text('{"name": "x"}\n', encoding="utf-8")
        self.run_fe()
        self.assertEqual(len(list((self.d / "R/fenm").glob("*/.complete"))), 2)
        self.run_fe(NPM_VER="11.0.0")
        self.assertEqual(len(list((self.d / "R/fenm").glob("*/.complete"))), 3)

    def test_a_missing_download_tool_is_fe_unavailable_never_no_tests(self):
        sysbin = self.d / "sys"
        sysbin.mkdir()
        for tool in ("sed", "awk", "grep", "tail", "cut", "mkdir", "find", "ls", "touch", "rm", "flock", "cat",
                     "cp", "mv", "timeout", "tr", "head", "tar", "xz", "sha256sum"):                    # no curl
            if shutil.which(tool):
                (sysbin / tool).symlink_to(shutil.which(tool))
        out = self.run_fe(path=str(sysbin))
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertIn("curl is not on PATH", out)
        self.assertNotIn("no-tests", out)

    def test_the_pinned_node_is_downloaded_verified_extracted_and_used(self):
        out = self.run_fe()
        self.assertEqual(SL.targeted_verdict(out)[0], "pass")
        v = SL.FE_NODE_VERSION
        node = next((self.d / "R/fenode").glob(f"v{v}-*"))
        self.assertTrue((node / ".complete").is_file() and (node / "bin/node").is_file())
        self.assertIn(f"{SL.FE_NODE_DIST}/v{v}/node-v{v}-linux-", (self.d / "curl.log").read_text(encoding="utf-8"))
        self.assertIn("ci --no-audit", (self.d / "calls.log").read_text(encoding="utf-8"))   # the tarball's npm ran
        self.assertIn("-xJf", (self.d / "tar.log").read_text(encoding="utf-8"))   # so the mismatch test is not vacuous

    def test_a_tarball_whose_hash_differs_from_the_pin_is_refused_and_never_used(self):
        with mock.patch.object(SL, "FE_NODE_SUMS", {"x64": "0" * 64, "arm64": "0" * 64}):
            out = self.run_fe()
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-node-hash-mismatch")   # its own loud reason
        self.assertIn("sha256 MISMATCH", out)
        self.assertIn("possible tampering", out)
        self.assertIn("NOT used", out)
        self.assertFalse((self.d / "tar.log").exists())                         # never extracted: verified first
        self.assertIn(f"got {self.sha}", out)
        self.assertEqual(list((self.d / "R/fenode").glob("*/bin")), [])              # nothing was extracted
        self.assertEqual(list((self.d / "R/fenode").glob("*/.complete")), [])
        self.assertEqual(len(list((self.d / "R/fenode").glob("*.failed"))), 1)
        self.assertFalse((self.d / "calls.log").exists())                           # no npm of that download ran

    def test_a_refused_download_is_not_retried_at_once(self):
        with mock.patch.object(SL, "FE_NODE_SUMS", {"x64": "0" * 64, "arm64": "0" * 64}):
            self.run_fe()
            again = self.run_fe()
        self.assertEqual(SL.targeted_verdict(again)[0], "skipped fe-node-hash-mismatch")
        self.assertIn("recorded under", again)
        self.assertEqual(len((self.d / "curl.log").read_text(encoding="utf-8").splitlines()), 1)

    def test_the_node_cache_is_reused_and_keyed_on_the_version(self):
        self.run_fe()
        self.run_fe()
        self.assertEqual(len((self.d / "curl.log").read_text(encoding="utf-8").splitlines()), 1)   # downloaded once
        with mock.patch.object(SL, "FE_NODE_VERSION", "22.99.9"):                              # a bump re-provisions
            self.pkg_rename("22.99.9")
            out = self.run_fe()
        self.assertEqual(SL.targeted_verdict(out)[0], "pass")
        self.assertEqual(len(list((self.d / "R/fenode").glob("*/.complete"))), 2)
        self.assertEqual(len((self.d / "curl.log").read_text(encoding="utf-8").splitlines()), 2)

    def pkg_rename(self, ver):
        """The fake release for another version: renamed tree, node reporting it, a new tarball and pin."""
        old = self.d / "pkg" / f"node-v{SL.FE_NODE_VERSION}-linux-x64"
        shutil.move(str(next((self.d / "pkg").iterdir())), str(old.parent / f"node-v{ver}-linux-x64"))
        self.pkg("node", f'echo "v{ver}"')
        self.sha = self.tarball()
        SL.FE_NODE_SUMS.update({"x64": self.sha, "arm64": self.sha})

    def test_an_extracted_node_that_is_not_the_pinned_version_is_refused(self):
        self.pkg("node", 'echo "v22.1.0"')
        sha = self.tarball()
        with mock.patch.object(SL, "FE_NODE_SUMS", {"x64": sha, "arm64": sha}):
            out = self.run_fe()
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertIn(f"the extracted node is not v{SL.FE_NODE_VERSION}", out)

    def test_the_version_constant_is_shared_by_the_url_the_cache_dir_and_the_check(self):
        with mock.patch.object(SL, "FE_NODE_VERSION", "22.99.9"):
            s = SL.targeted_fe_script()
        self.assertIn('d="$R/fenode/v22.99.9-$a"', s)
        self.assertIn('/v22.99.9/node-v22.99.9-linux-$a.tar.xz', s)
        self.assertIn('= "v22.99.9" ]', s)                                          # the post-extract check
        self.assertNotIn(SL.FE_NODE_VERSION, s)
        self.assertEqual(SL.FE_NODE_DIST, "https://nodejs.org/dist")

    def test_the_pinned_version_meets_the_frontends_engines_floor(self):
        self.assertGreaterEqual(tuple(map(int, SL.FE_NODE_VERSION.split("."))), (22, 22, 2))
        self.assertEqual(set(SL.FE_NODE_SUMS), {"x64", "arm64"})
        self.assertTrue(all(len(h) == 64 and int(h, 16) >= 0 for h in SL.FE_NODE_SUMS.values()))

    def test_a_failing_npm_ci_is_fe_unavailable_and_not_retried_at_once(self):
        out = self.run_fe(NPM_RC="1")
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertIn("npm ci rc=1: npm ERR! boom", out)
        self.assertEqual(list((self.d / "R/fenm").glob("*/.complete")), [])
        self.assertEqual(len(list((self.d / "R/fenm").glob("*.failed"))), 1)
        again = self.run_fe(NPM_RC="1")
        self.assertIn("recorded under", again)
        self.assertEqual((self.d / "calls.log").read_text(encoding="utf-8").count("ci"), 1)

    def test_a_lockfile_the_pr_broke_is_a_pr_failure_not_unavailable_and_stays_one(self):
        msg = "npm ERR! `npm ci` can only install with an existing package-lock.json (EUSAGE)"
        out = self.run_fe(NPM_RC="1", NPM_MSG=msg)
        self.assertEqual(SL.targeted_verdict(out)[0], f"fail npm ci: {msg}")
        again = self.run_fe(NPM_RC="1", NPM_MSG=msg)                              # the recorded kind is kept
        self.assertTrue(SL.targeted_verdict(again)[0].startswith("fail npm ci: "))
        self.assertEqual((self.d / "calls.log").read_text(encoding="utf-8").count("ci"), 1)

    def test_an_npm_ci_over_its_own_budget_is_killed_with_a_short_lived_marker(self):
        with mock.patch.object(SL, "TARGETED_FE_INSTALL_TIMEOUT", 3), mock.patch.object(SL, "VENV_KILL_GRACE", 1):
            out = self.run_fe(NPM_SLEEP="30")
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertIn("npm ci timed out", out)
        self.assertEqual(list((self.d / "R/fenm").glob("*/.complete")), [])
        self.assertEqual(len(list((self.d / "R/fenm").glob("*.timedout"))), 1)
        self.assertEqual(list((self.d / "R/fenm").glob("*.failed")), [])

    def test_a_cold_install_does_not_eat_vitests_own_budget(self):
        with mock.patch.object(SL, "TARGETED_FE_TIMEOUT", 2):                  # shorter than the 3s install
            out = self.run_fe(NPM_DELAY="3")
        self.assertEqual(SL.targeted_verdict(out)[0], "pass")

    def test_no_time_left_for_vitest_is_a_named_skip_never_a_timeout_failure(self):
        with mock.patch.object(SL, "TARGETED_FE_TIMEOUT", 0):
            out = self.run_fe()
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-budget")
        self.assertNotIn("rc=124", out)

    def test_a_budget_spent_waiting_for_the_cache_lock_skips_and_writes_no_failed_marker(self):
        self.run_fe()
        cache = next((self.d / "R/fenm").glob("*/.complete")).parent
        (cache / ".complete").unlink()                                          # a rebuild is needed
        holder = subprocess.Popen(["flock", "-x", f"{cache}.lock", "sleep", "30"])
        self.addCleanup(holder.kill)
        time.sleep(0.5)
        with mock.patch.object(SL, "TARGETED_FE_INSTALL_TIMEOUT", 1):
            out = self.run_fe()
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-budget")
        self.assertEqual(list((self.d / "R/fenm").glob("*.failed")), [])
        self.assertEqual(list((self.d / "R/fenm").glob("*.timedout")), [])

    def test_a_run_that_ran_no_test_files_is_never_a_pass(self):
        for text, rc in (("", 0), (" No test files found, exiting with code 1\n", 1)):
            out = self.run_fe(text, rc=rc)
            self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-no-tests-ran", text)

    def test_vitest_that_cannot_execute_is_unavailable(self):
        for rc in (126, 127):
            self.assertEqual(SL.targeted_verdict(self.run_fe(rc=rc))[0], "skipped fe-unavailable")

    def engines(self, floor):
        (self.d / "W/autobot-frontend/package.json").write_text(
            '{"engines": {"node": ">=%s"}, "scripts": {"node": "x"}}\n' % floor, encoding="utf-8")

    def test_a_node_below_the_engines_floor_is_still_refused_as_defence_in_depth(self):
        self.engines("22.99.0")                                                 # the floor moved past the pin
        out = self.run_fe()
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-node-below-engines")
        self.assertIn(f"node {SL.FE_NODE_VERSION} is below autobot-frontend engines.node >=22.99.0", out)
        self.assertFalse((self.d / "calls.log").exists())                       # no npm ci was started

    def test_versions_are_compared_numerically_not_as_strings(self):
        for floor in ("22.9.0", SL.FE_NODE_VERSION):                            # 22.9.0 < 22.24.0 numerically
            self.engines(floor)
            self.assertEqual(SL.targeted_verdict(self.run_fe())[0], "pass", floor)

    def test_no_engines_floor_means_no_check(self):
        self.assertEqual(SL.targeted_verdict(self.run_fe())[0], "pass")

    def test_eintegrity_is_a_registry_glitch_not_a_pr_fault(self):
        out = self.run_fe(NPM_RC="1", NPM_MSG="npm ERR! code EINTEGRITY sha512 mismatch for left-pad")
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertNotIn("@@NPMFAIL", out)

    def test_a_slow_download_does_not_starve_the_extraction(self):
        with mock.patch.object(SL, "TARGETED_FE_NODE_TIMEOUT", 6), mock.patch.object(SL, "VENV_KILL_GRACE", 1):
            out = self.run_fe(CURL_DELAY="3", TAR_DELAY="4")        # 4s tar > the 3s the node clock has left
        self.assertEqual(SL.targeted_verdict(out)[0], "pass")
        self.assertEqual(list((self.d / "R/fenode").glob("*.timedout")), [])

    def test_a_download_over_its_budget_leaves_a_short_lived_timeout_marker(self):
        with mock.patch.object(SL, "TARGETED_FE_NODE_TIMEOUT", 3), mock.patch.object(SL, "VENV_KILL_GRACE", 1):
            out = self.run_fe(CURL_SLEEP="30")
            again = self.run_fe(CURL_SLEEP="30")
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertEqual(len(list((self.d / "R/fenode").glob("*.timedout"))), 1)
        self.assertEqual(list((self.d / "R/fenode").glob("*.failed")), [])
        self.assertIn("timed out under", again)
        self.assertEqual(len((self.d / "curl.log").read_text(encoding="utf-8").splitlines()), 1)

    def test_an_aarch64_host_gets_the_arm64_release_and_its_own_hash(self):
        self.stub("uname", f'if [ "$1" = -m ]; then echo aarch64; else exec {shutil.which("uname")} "$@"; fi')
        with mock.patch.object(SL, "FE_NODE_SUMS", {"x64": "0" * 64, "arm64": self.sha}):
            out = self.run_fe()
        self.assertEqual(SL.targeted_verdict(out)[0], "pass")
        self.assertIn("-linux-arm64.tar.xz", (self.d / "curl.log").read_text(encoding="utf-8"))
        self.assertTrue((self.d / "R/fenode" / f"v{SL.FE_NODE_VERSION}-arm64" / ".complete").is_file())

    def test_an_unpinned_arch_is_unavailable_not_a_download(self):
        self.stub("uname", f'if [ "$1" = -m ]; then echo riscv64; else exec {shutil.which("uname")} "$@"; fi')
        out = self.run_fe()
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertFalse((self.d / "curl.log").exists())

    def test_leftovers_of_a_killed_download_are_replaced_not_trusted(self):
        node = self.d / "R/fenode" / f"v{SL.FE_NODE_VERSION}-x64"
        node.mkdir(parents=True)
        (node / "junk").write_text("partial", encoding="utf-8")
        Path(f"{node}.dl").write_text("half a tarball", encoding="utf-8")
        out = self.run_fe()
        self.assertEqual(SL.targeted_verdict(out)[0], "pass")
        self.assertFalse((node / "junk").exists())
        self.assertFalse(Path(f"{node}.dl").exists())

    def test_vitests_writable_dirs_are_real_copies_the_rest_is_hardlinked(self):
        self.run_fe()
        cached = next((self.d / "R/fenm").glob("*/node_modules"))
        mine = self.d / "W/autobot-frontend/node_modules"
        mine_meta, cached_meta = mine / ".vite/deps/meta.json", cached / ".vite/deps/meta.json"
        self.assertNotEqual(mine_meta.stat().st_ino, cached_meta.stat().st_ino)
        with open(mine_meta, "a", encoding="utf-8") as fh:                                  # writable
            fh.write("more")
        self.assertEqual(cached_meta.read_text(encoding="utf-8"), "cached\n")
        self.assertEqual((mine / ".bin/vitest").stat().st_ino, (cached / ".bin/vitest").stat().st_ino)

    def test_the_build_children_do_not_inherit_the_cache_lock_descriptors(self):
        self.run_fe(FD_PROBE="1")
        for who in ("fds", "fds_curl", "fds_tar", "fds_vitest"):                  # npm ci, curl, tar, vitest
            probe = (self.d / f"{who}.txt").read_text(encoding="utf-8")
            self.assertTrue(probe.strip(), who)                                     # the probe really ran
            self.assertNotIn(".lock", probe, who)

    def test_no_test_files_found_text_does_not_hide_a_run_that_reported_test_files(self):
        out = self.run_fe(GREEN + "stdout | No test files found in the fixture dir\n")
        self.assertEqual(SL.targeted_verdict(out)[0], "pass")

    def test_a_failed_writable_copy_is_fe_unavailable_and_leaves_no_partial_directory(self):
        self.stub("cp", f'case "$*" in *.vite.w*) mkdir -p "${{@: -1}}"; exit 1;; esac; exec {shutil.which("cp")} "$@"')
        out = self.run_fe()
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")
        self.assertIn("node_modules/.vite could not be made writable", out)
        partial = self.d / "W/autobot-frontend/node_modules/.vite.w"
        self.assertFalse(partial.exists())                                     # the stub made it, rm -rf removed it
        self.assertNotIn("@@VITEST", out)

    def test_a_missing_ionice_falls_back_to_plain_nice(self):
        self.stub("ionice", "exit 1")
        self.assertEqual(SL.targeted_verdict(self.run_fe())[0], "pass")

    def test_failing_ids_are_capped_with_a_count_of_the_rest(self):
        text = "".join(f" FAIL  src/f{i}.test.ts > t{i}\n" for i in range(SL.TARGETED_FE_MAX_IDS + 5))
        out = self.run_fe(text + " Test Files  25 failed (25)\n", rc=1)
        self.assertEqual(out.count("@@VFAIL "), SL.TARGETED_FE_MAX_IDS + 1)
        self.assertTrue(SL.targeted_verdict(out)[0].endswith("; +5 more"))

    def test_the_gc_keeps_the_newest_caches_never_the_one_in_use_and_removes_lock_files(self):
        keep = SL.TARGETED_FE_KEEP
        for i in range(keep + 2):
            c = self.d / "R/fenm" / f"old {i}"                                  # spaces in a path are safe
            (c / "node_modules/.bin").mkdir(parents=True)
            os.utime(c, (1000 + i, 1000 + i))
        self.run_fe()
        left = sorted(p.name for p in (self.d / "R/fenm").iterdir() if p.is_dir())
        self.assertEqual(len(left), keep)
        self.assertNotIn("old 0", left)
        self.assertTrue(any(not n.startswith("old") for n in left))             # the one just built
        self.assertFalse((self.d / "R/fenm" / "old 0.lock").exists())

    def test_the_gc_spares_a_cache_another_run_holds_a_shared_lock_on(self):
        keep = SL.TARGETED_FE_KEEP
        for i in range(keep + 2):
            c = self.d / "R/fenm" / f"old{i}"
            (c / "node_modules/.bin").mkdir(parents=True)
            os.utime(c, (1000 + i, 1000 + i))
        holder = subprocess.Popen(["flock", "-s", str(self.d / "R/fenm/old0.lock"), "sleep", "30"])
        self.addCleanup(holder.kill)
        time.sleep(0.5)
        self.run_fe()
        self.assertTrue((self.d / "R/fenm/old0").is_dir())                      # in use: kept
        self.assertFalse((self.d / "R/fenm/old1").exists())


@unittest.skipUnless(shutil.which("flock"), "needs flock")
class SelectShell(unittest.TestCase):
    """targeted_select_script run for real in a temp checkout: scan crash, half caps, config-change reporting."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        (self.d / APP / "src").mkdir(parents=True)
        (self.d / APP / "src/a.ts").write_text("export const a = 1\n", encoding="utf-8")
        (self.d / APP / "src/a.test.ts").write_text("import { a } from './a'\n", encoding="utf-8")

    def run_select(self, fe, sel=(), **patch):
        with contextlib.ExitStack() as st:
            for name, value in patch.items():
                st.enter_context(mock.patch.object(SL, name, value))
            prog = (f'set -u; W={self.d}/w; cd {self.d}; SEL=({" ".join(sel)}); HS=0\n'
                    + SL.targeted_select_script(fe) + 'echo REACHED\n')
        r = subprocess.run([shutil.which("bash"), "-c", prog], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout + r.stderr

    def test_a_scan_crash_is_fe_unavailable_never_no_tests(self):
        out = self.run_select([f"{APP}/src/a.ts"], FE_SCAN_PY="import sys\nsys.exit(3)\n")
        self.assertIn("@@HALFSKIP fe-unavailable", out)
        self.assertIn("scan crashed (rc=3)", out)
        self.assertNotIn("no-tests", out)
        self.assertNotIn("REACHED", out)
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-unavailable")

    def test_a_clean_selection_continues_to_the_runners(self):
        out = self.run_select([f"{APP}/src/a.ts"])
        self.assertIn("REACHED", out)
        self.assertNotIn("@@HALFSKIP", out)

    def test_nothing_selected_is_no_tests_decided_by_the_host(self):
        out = self.run_select([f"{APP}/src/other.ts"])
        self.assertIn("@@SKIP no-tests", out)

    def test_a_config_change_names_the_incomplete_selection_even_when_nothing_is_selected(self):
        out = self.run_select([f"{APP}/package.json"])
        self.assertIn("@@HALFSKIP fe-selection-incomplete", out)
        self.assertNotIn("no-tests", out)
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped fe-selection-incomplete")

    def test_a_python_half_over_its_cap_does_not_stop_the_frontend_half(self):
        out = self.run_select([f"{APP}/src/a.ts"], sel=("a_test.py", "b_test.py"), TARGETED_MAX=1)
        self.assertIn("@@HALFSKIP too-many", out)
        self.assertIn("REACHED", out)

    def test_a_frontend_half_over_its_cap_does_not_stop_the_python_half(self):
        out = self.run_select([f"{APP}/src/a.ts"], sel=("a_test.py",), TARGETED_FE_MAX=0)
        self.assertIn("@@HALFSKIP too-many", out)
        self.assertIn("REACHED", out)

    def test_both_halves_over_their_cap_is_too_many(self):
        out = self.run_select([f"{APP}/src/a.ts"], sel=("a_test.py", "b_test.py"), TARGETED_MAX=1, TARGETED_FE_MAX=0)
        self.assertNotIn("REACHED", out)
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped too-many")


class Misc(unittest.TestCase):
    def test_the_pin_is_one_constant_the_node_cache_and_the_wheel_requirement_share(self):
        self.assertIn(f"nodejs-wheel-binaries=={SL.NODE_WHEEL_VERSION}", SL.NODE_REQ)
        self.assertTrue(SL.NODE_WHEEL_VERSION.startswith(SL.NODE_MAJOR + "."))
        self.assertIn(f'ND="$R/node/{SL.NODE_WHEEL_VERSION}"', SL.venv_script(100))   # a bump is a new directory


    def test_the_rc_markers_are_anchored_to_a_line_start(self):
        self.assertIsNone(SL.parse_precheck("note @@PYTEST rc=1 seconds=2\n")["pytest_rc"])
        self.assertEqual(SL.parse_precheck("x\n@@PYTEST rc=1 seconds=2\n")["pytest_rc"], 1)

    def test_removed_and_renamed_paths_are_kept_for_the_selection(self):
        rows = "modified\t{a}/src/a.ts\t\nremoved\t{a}/src/gone.ts\t\nrenamed\t{a}/src/new.ts\t{a}/src/old.ts\n"
        with mock.patch.object(SL, "gh_api", return_value=(0, rows.format(a=APP), "")):
            files = SL.pr_changed_files(9)
        self.assertEqual(files, [f"{APP}/src/a.ts", f"{APP}/src/new.ts"])        # a removed file is nothing to run
        self.assertEqual(SL.PR_GONE[9], [f"{APP}/src/gone.ts", f"{APP}/src/old.ts"])
        self.assertEqual(SL.fe_changed_files(files, SL.PR_GONE[9])[-2:], [f"{APP}/src/gone.ts", f"{APP}/src/old.ts"])

    def test_only_frontend_modules_and_config_are_frontend_changes(self):
        got = SL.fe_changed_files([f"{APP}/src/a.vue", f"{APP}/README.md", f"{APP}/src/a.css", f"{APP}/.npmrc",
                                   f"{APP}/package.json", f"{APP}/src/a.png", "autobot-backend/a.py"])
        self.assertEqual(got, [f"{APP}/src/a.vue", f"{APP}/README.md", f"{APP}/src/a.css", f"{APP}/.npmrc",
                               f"{APP}/package.json"])                               # styles and docs are imported too

    def test_a_frontend_half_that_did_not_run_is_said_loudly(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            SL.report_targeted(5, "", "skipped fe-unavailable", [])
        self.assertIn("#5: the frontend half did NOT run (skipped fe-unavailable)", err.getvalue())
        self.assertIn("UNCHECKED", err.getvalue())

    def test_the_backend_venv_is_built_only_when_a_pytest_file_is_selected(self):
        s = SL.targeted_script(7, [], "t", "m" * 40, "h" * 40, (f"{APP}/src/a.ts",))
        self.assertIn('if [ "${#SEL[@]}" -gt 0 ]; then\nvkey K', s)
        self.assertIn('[ -z "$V" ] || export PATH=', s)
        py = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40)
        self.assertIn("if true; then\nvkey K", py)

    def test_the_node_wheel_venv_is_not_built_for_a_frontend_only_run(self):
        fe = SL.targeted_script(7, [], "t", "m" * 40, "h" * 40, (f"{APP}/src/a.ts",))
        self.assertIn('if [ "${#SEL[@]}" -gt 0 ]; then\nexport GITHUB_WORKSPACE', fe)
        py = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40)
        self.assertNotIn("then\nexport GITHUB_WORKSPACE", py)
        for script in (fe, py):
            r = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_selection_that_may_be_incomplete_says_the_specs_ran_and_passed(self):
        v = "skipped fe-selection-incomplete"
        ran = SL.fe_skip_message(5, "@@VITEST rc=0 n=1 files=1\n", v)
        self.assertIn("ran and passed", ran)
        self.assertIn("advisory", ran)
        self.assertIn("does not block landing", ran)
        self.assertIn("did NOT run", SL.fe_skip_message(5, "", v))
        self.assertIn("did NOT run", SL.fe_skip_message(5, "@@VITEST rc=0 n=1 files=1\n", "skipped fe-budget"))
        pytest_only = SL.fe_skip_message(5, "@@PYTEST rc=0 seconds=1\n", v)          # no vitest spec ran
        self.assertIn("did NOT run", pytest_only)
        self.assertNotIn("ran and passed", pytest_only)

    def test_the_node_download_url_must_be_https_and_is_shell_quoted(self):
        with mock.patch.object(SL, "FE_NODE_DIST", "http://mirror.example/dist"), self.assertRaises(SystemExit):
            SL.targeted_fe_script()
        with mock.patch.object(SL, "FE_NODE_DIST", "https://mirror.example/a'c"):
            s = SL.targeted_fe_script()
        self.assertIn("FEDIST='https://mirror.example/a'\"'\"'c'", s)
        self.assertIn("--proto '=https' --proto-redir '=https'", s)

    def test_the_node_download_base_is_validated_and_normalised(self):
        self.assertEqual(SL.fe_node_dist("HTTPS://nodejs.org/dist/"), "https://nodejs.org/dist")
        self.assertEqual(SL.fe_node_dist("https://mirror.example/a//"), "https://mirror.example/a")
        for bad in ("http://nodejs.org/dist", "ftp://x/dist", "https://user:pw@nodejs.org/dist",
                    "https://nodejs.org@evil.example/dist", "https:///dist", "https://h/d?x=1", "https://h/d#f",
                    "nodejs.org/dist", "https://:80/d", "https://h:99999/d", "https://h:abc/d", "https://[::1/d",
                    "https://h/d;p=1", "https://h/a b", "https://h/d\n"):
            with self.assertRaises(SystemExit, msg=bad) as e:
                SL.fe_node_dist(bad)
            self.assertEqual(e.exception.code, 2)

    def test_the_download_base_is_checked_with_the_budget_before_anything_runs(self):
        with mock.patch.object(SL, "FE_NODE_DIST", "https://u@h/d"), self.assertRaises(SystemExit):
            SL.check_targeted_budget()
        with mock.patch.object(SL, "FE_NODE_DIST", "https://h/d/"):
            self.assertIn("FEDIST=https://h/d\n", SL.targeted_fe_script().replace("; ", "\n"))   # no `//v22...`

    def test_every_remote_script_takes_its_niceness_from_the_one_constant(self):
        with mock.patch.object(SL, "PRECHECK_NICE", 7):
            scripts = (SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40), SL.targeted_fe_script(),
                       SL.precheck_setup_script("ref", "tag"), SL.precheck_run_script(),
                       SL.short_check_run_script(""), SL.guard_run_function(), SL.scan_passes_sh(),
                       SL.guard_run_script(["a"], [], ""))
        for script in scripts:
            self.assertNotIn("nice -n 19", script)
            self.assertIn("nice -n 7", script)

    def test_the_older_niceness_variable_is_still_accepted_and_the_new_one_wins(self):
        def nice(env):
            r = subprocess.run([sys.executable, "-I", "-c", "import importlib.machinery as m, importlib.util as u;"
                                f"l=m.SourceFileLoader('x','{SCRIPTS / 'stack-land'}');"
                                "mod=u.module_from_spec(u.spec_from_loader('x',l));l.exec_module(mod);"
                                "print(mod.PRECHECK_NICE)"], capture_output=True, text=True, env=env)
            return r.stdout.strip()
        base = {"PATH": os.environ["PATH"]}
        self.assertEqual(nice(base), "19")
        self.assertEqual(nice({**base, "STACK_LAND_TARGETED_NICE": "5"}), "5")
        self.assertEqual(nice({**base, "STACK_LAND_TARGETED_NICE": "5", "STACK_LAND_PRECHECK_NICE": "3"}), "3")

    def test_niceness_is_a_constant_and_the_selection_covers_styles_and_config(self):
        with mock.patch.object(SL, "PRECHECK_NICE", 7):
            self.assertIn("nice -n 7", SL.targeted_fe_script())
        got = SL.fe_changed_files([f"{APP}/src/a.css", f"{APP}/src/i.svg", f"{APP}/.env.test",
                                   f"{APP}/vitest.workspace.ts", f"{APP}/tailwind.config.js",
                                   f"{APP}/postcss.config.cjs", f"{APP}/src/a.png"])
        self.assertEqual(len(got), 6)
        for cfg in (".env.test", "vitest.workspace.ts", "tailwind.config.js", "postcss.config.cjs"):
            self.assertIsNotNone(SL.FE_CONFIG_RE.match(f"{APP}/{cfg}"), cfg)

    def test_an_empty_pytest_selection_is_safe_under_set_u(self):
        s = SL.targeted_script(7, [], "t", "m" * 40, "h" * 40, (f"{APP}/src/a.ts",))
        self.assertIn('[ "${#GRP[@]}" -eq 0 ] || printf', s)


if __name__ == "__main__":
    unittest.main()
