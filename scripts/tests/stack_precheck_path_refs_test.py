"""stack-land --precheck-targeted selects the test files that NAME a changed file (#238): the merged tree is searched
locally (one `git grep -l -z`, no path split on a separator), the host adds the hits within the room left under the
cap and names why each ADDED one was selected, and a failed or over-full search is never a pass."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, io, os, subprocess, tempfile, unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("sl_path_refs", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_path_refs", loader))
loader.exec_module(SL)
MON = "autobot-infrastructure/shared/scripts/monitoring/start_monitoring.py"
GEN = "autobot-infrastructure/shared/scripts/gen_frontend_types.py"
SETTINGS = "autobot-backend/settings.py"
MONTEST = "repo_tests/infra_monitoring_import_path_15643_test.py"
FILES = {
    MONTEST: "p = ROOT / 'monitoring' / 'start_monitoring.py'\n",
    "repo_tests/unrelated_test.py": "import json\n",
    "repo_tests/test_generic_init.py": "open('pkg/__init__.py')\n",
    "repo_tests/conftest.py": "# names start_monitoring.py but is not a test file\n",
    "autobot-backend/tests/test_imports_script.py": "import gen_frontend_types\n",
    "autobot-backend/tests/helper_data.py": "start_monitoring.py gen_frontend_types.py\n",
    "repo_tests/test_dotted_import.py": "from pkg.sub.gen_frontend_types import X\n",
    "repo_tests/test_quoted_name.py": 'MODULE = "gen_frontend_types"\n',
    "repo_tests/test_dict_key.py": 'CFG = {"settings": 1}\n',
    "repo_tests/test_docstring_only.py": '"""Mentions settings in prose; the settings are not imported here."""\n',
    "repo_tests/test_loads_settings.py": "from settings import LIMIT\n",
    "tools/helper.py": "start_monitoring.py\n",
    "docs/notes.md": "see start_monitoring.py\n",
    "tests_not/x_test.py": "start_monitoring.py\n",
}
ENV_GIT = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def run(root, *cmd, env=None):
    e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    e.update(ENV_GIT)
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *cmd], env=e,
                          check=True, capture_output=True, text=True).stdout.strip()


class Fixture(unittest.TestCase):
    """A work tree (`self.work`, the merged tree) and a scratch clone whose origin serves refs/pull/7/merge."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.work, self.origin, self.scratch = base / "work", base / "origin.git", base / "scratch"
        self.work.mkdir()
        for rel, text in FILES.items():
            (self.work / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.work / rel).write_text(text, encoding="utf-8")
        run(self.work, "init", "-q")
        run(self.work, "add", "-A")
        run(self.work, "commit", "-qm", "x")
        self.sha = run(self.work, "rev-parse", "HEAD")
        run(base, "clone", "-q", "--bare", str(self.work), str(self.origin))
        run(self.origin, "update-ref", "refs/pull/7/merge", self.sha)
        run(base, "clone", "-q", str(self.origin), str(self.scratch))
        for p in (mock.patch.object(SL, "SCRATCH", self.scratch), mock.patch.dict(os.environ, ENV_GIT)):
            p.start()
            self.addCleanup(p.stop)

    def refs(self, files, sha=None):
        needles, _ = SL.path_ref_needles(files)
        return SL.path_ref_refs(7, sha or self.sha, needles)

    def sel(self, refs, initial=("a_test.py",), failed=""):
        """(SEL, output lines, HS) of the remote fragment run in the work tree, as the host runs it."""
        script = (f'set -u; HS=0; SEL=({" ".join(initial)})\n' + SL.path_ref_script(refs, failed)
                  + 'printf "SEL %s\\n" "${SEL[@]}"; echo "HS=$HS"\n')
        out = subprocess.run(["bash", "-c", script], cwd=self.work, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.splitlines()
        return ([l[4:] for l in lines if l.startswith("SEL ")],
                [l for l in lines if not l.startswith(("SEL ", "HS="))], lines[-1])


class Search(Fixture):
    def test_a_changed_script_selects_the_test_that_names_it_by_path_and_says_why(self):
        refs, why_not = self.refs([MON])
        self.assertEqual(why_not, "")
        self.assertEqual(refs, [(MONTEST, f"{MONTEST} names start_monitoring.py")])

    def test_a_test_that_only_imports_the_module_is_found_by_the_stem(self):
        refs, _ = self.refs([GEN])
        self.assertEqual([t for t, _ in refs], ["autobot-backend/tests/test_imports_script.py",
                                                "repo_tests/test_dotted_import.py", "repo_tests/test_quoted_name.py"])
        self.assertIn("names import gen_frontend_types", refs[0][1])
        self.assertIn("names .gen_frontend_types import", refs[1][1])      # from pkg.sub.gen_frontend_types import X
        self.assertIn("names \"gen_frontend_types\"", refs[2][1])          # an underscore stem is safe quoted

    def test_a_stem_matches_import_shapes_only_never_prose(self):
        refs, _ = self.refs([SETTINGS])
        self.assertEqual([t for t, _ in refs], ["repo_tests/test_loads_settings.py"])      # not the dict key "settings"
        self.assertEqual(refs[0][1], "repo_tests/test_loads_settings.py names from settings")

    def test_the_merge_ref_is_one_forced_ref_per_pr_that_never_accumulates(self):
        for _ in range(2):
            self.refs([MON])
        listed = run(self.scratch, "for-each-ref", "--format=%(refname)", "refs/stack-pr-merge").split()
        self.assertEqual(listed, ["refs/stack-pr-merge/7"])

    def test_a_name_in_a_non_test_file_pulls_nothing_in(self):
        refs, _ = self.refs([MON, GEN])
        picked = [t for t, _ in refs]
        for non_test in ("tools/helper.py", "docs/notes.md", "repo_tests/conftest.py", "tests_not/x_test.py",
                         "autobot-backend/tests/helper_data.py", "repo_tests/unrelated_test.py"):
            self.assertNotIn(non_test, picked)

    def test_a_generic_name_is_searched_as_parent_and_name_and_listed_first(self):
        refs, _ = self.refs([MON, "pkg/__init__.py"])
        self.assertEqual([t for t, _ in refs], ["repo_tests/test_generic_init.py", MONTEST])
        self.assertEqual(refs[0][1], "repo_tests/test_generic_init.py names pkg/__init__.py")

    def test_a_moved_merge_ref_or_a_failed_grep_is_a_named_why_not_never_an_empty_pass(self):
        refs, why_not = self.refs([MON], sha="0" * 40)
        self.assertEqual((refs, "unreadable or moved" in why_not), ([], True))
        real = SL.git
        with mock.patch.object(SL, "git", side_effect=lambda *a, **k: (2, "", "bad pathspec")
                               if a[0] == "grep" else real(*a, **k)):
            refs, why_not = self.refs([MON])
        self.assertEqual((refs, why_not), ([], "git grep failed rc=2: bad pathspec"))

    def test_no_hit_is_an_empty_search_without_a_why_not(self):
        self.assertEqual(self.refs(["autobot-backend/some_unnamed_script.py"]), ([], ""))


class Needles(unittest.TestCase):
    def test_tiers_stem_parent_and_generic_names(self):
        self.assertEqual(SL.path_ref_needles([MON, "a/__init__.py", "x/a.py", "docs/CLAUDE.md", "README.md"])[0],
                         ["start_monitoring.py", "import start_monitoring", "from start_monitoring",
                          ".start_monitoring import", ".start_monitoring as ", '"start_monitoring"',
                          "'start_monitoring'", "a/__init__.py", "x/a.py", "docs/CLAUDE.md"])
        self.assertEqual(SL.path_ref_needles([SETTINGS])[0],               # no underscore: no quoted forms
                         ["settings.py", "import settings", "from settings", ".settings import", ".settings as "])
        for name in ("pyproject.toml", "requirements.txt", "tsconfig.json", "docker-compose.yml", "ci.yml",
                     ".gitignore", "package.json"):
            self.assertEqual(SL.path_ref_needles([f"d/{name}"])[0], [f"d/{name}"], name)

    def test_a_name_with_a_line_break_or_an_empty_one_is_skipped_and_reported(self):
        self.assertEqual(SL.path_ref_needles(["a/bad\nname.py", "a/bad\rname.py", "dir/", "ok/long_enough.sh"]),
                         (["long_enough.sh"], ["a/bad\nname.py", "a/bad\rname.py", "dir/"]))

    def test_a_changed_test_file_adds_no_needle(self):
        self.assertEqual(SL.path_ref_needles(["repo_tests/x_test.py", "a/test_b.py"]), ([], []))


class Remote(Fixture):
    def refs3(self):
        return [(f"repo_tests/{n}_test.py", f"repo_tests/{n}_test.py names thing") for n in ("a", "b", "c")]

    def test_the_hits_are_added_and_only_added_ones_are_named(self):
        for n in ("a", "b", "c"):
            (self.work / f"repo_tests/{n}_test.py").write_text("x\n", encoding="utf-8")
        with mock.patch.object(SL, "TARGETED_REF_MAX", 2):
            sel, lines, hs = self.sel(self.refs3())
        self.assertEqual((sel, hs), (["a_test.py", "repo_tests/a_test.py", "repo_tests/b_test.py"], "HS=1"))
        self.assertEqual([l for l in lines if l.startswith("@@WHY")],
                         ["@@WHY repo_tests/a_test.py names thing", "@@WHY repo_tests/b_test.py names thing"])
        self.assertIn("@@HALFSKIP path-ref-too-many", lines)
        self.assertTrue([l for l in lines if l.startswith("@@WARN") and "repo_tests/c_test.py" in l], lines)

    def test_a_full_selection_leaves_no_room_and_names_everything_dropped(self):
        for n in ("a", "b", "c"):
            (self.work / f"repo_tests/{n}_test.py").write_text("x\n", encoding="utf-8")
        with mock.patch.object(SL, "TARGETED_MAX", 3):
            sel, lines, _ = self.sel(self.refs3(), initial=["p_test.py", "q_test.py", "r_test.py"])
        self.assertEqual(sel, ["p_test.py", "q_test.py", "r_test.py"])
        self.assertFalse([l for l in lines if l.startswith("@@WHY")])
        self.assertIn("@@HALFSKIP path-ref-too-many", lines)
        self.assertIn("repo_tests/a_test.py repo_tests/b_test.py repo_tests/c_test.py", " ".join(lines))

    def test_a_missing_file_and_an_already_selected_test_add_nothing(self):
        sel, lines, hs = self.sel([(MONTEST, "x")], initial=[MONTEST])
        self.assertEqual((sel, lines, hs), ([MONTEST], [], "HS=0"))
        sel, lines, _ = self.sel([("repo_tests/gone_test.py", "x")])
        self.assertEqual((sel, lines), (["a_test.py"], []))

    def test_a_failed_search_warns_and_is_a_halfskip(self):
        _, lines, hs = self.sel([], failed="git grep failed rc=2: x")
        self.assertEqual(hs, "HS=1")                     # so an empty selection cannot be reported as no-tests
        self.assertIn("@@HALFSKIP path-ref-failed", lines)
        self.assertTrue(lines[0].startswith("@@WARN path-ref: git grep failed rc=2: x"), lines)

    def test_nothing_to_add_emits_nothing_and_the_whole_script_stays_valid_bash(self):
        self.assertEqual(SL.path_ref_script([]), "")
        script = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40, refs=([(MONTEST, "w")], "failed"))
        self.assertIn("REFT=(", script)
        self.assertEqual(subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True).returncode, 0)
        self.assertNotIn("REFT", SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40))
        self.assertLess(script.index("\nHS=0\n"), script.index("@@HALFSKIP path-ref-failed"))
        self.assertIn('[ "$HS" = 1 ] || echo "@@SKIP no-tests"', script)

    def test_the_verdict_of_an_over_full_or_failed_search_is_skipped_never_pass(self):
        for tag in ("path-ref-too-many", "path-ref-failed"):
            self.assertEqual(SL.targeted_verdict(f"@@PYTEST rc=0 seconds=1\n@@HALFSKIP {tag}\n")[0], f"skipped {tag}")

    def test_an_overflowing_selection_that_ran_green_is_partial_not_skipped(self):        # #265
        out = "@@PYTEST rc=0 seconds=1\n@@HALFSKIP path-ref-too-many\n@@PARTIAL 12 31\n"
        self.assertEqual(SL.targeted_verdict(out)[0], "partial: 12 of 31 selected")

    def test_an_overflowing_selection_with_a_failing_test_is_still_a_fail(self):          # #265
        out = ("@@PYTEST rc=1 seconds=1\n@@FAIL FAILED repo_tests/x_test.py::t - boom\n"
               "@@HALFSKIP path-ref-too-many\n@@PARTIAL 12 31\n")
        self.assertTrue(SL.targeted_verdict(out)[0].startswith("fail "))

    def test_the_remote_script_reports_how_many_of_the_selection_fit(self):               # #265
        script = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40, refs=([(MONTEST, "w")], ""))
        self.assertIn('@@PARTIAL ${#SEL[@]}', script)

    def test_the_report_prints_each_why_once(self):
        out = "@@WHY repo_tests/x_test.py names old_name.py\n@@WHY repo_tests/x_test.py names old_name.py\n"
        with mock.patch("builtins.print") as pr:
            SL.report_targeted(5, out, "pass", [])
        self.assertEqual([c.args[0] for c in pr.call_args_list],
                         ["#5 selected by name: repo_tests/x_test.py names old_name.py"])


class One(unittest.TestCase):
    def one(self, files, refs):
        with mock.patch.dict(os.environ, {"SIDE_TEST_HOST": "h", "SIDE_TEST_USER": "u", "SIDE_TEST_KEY": "k"}), \
                mock.patch.object(SL, "pr_changed_files", return_value=files), \
                mock.patch.object(SL, "pr_merge_info", return_value=("m" * 40, "h" * 40, "")), \
                mock.patch.object(SL, "path_ref_refs", return_value=refs) as search, \
                mock.patch.object(SL, "ssh_run", return_value=(0, "@@SKIP no-tests\n")) as ssh, \
                redirect_stderr(io.StringIO()) as err:
            return SL.targeted_one(5), ssh, search, err.getvalue()

    def test_a_doc_only_pr_with_no_hit_returns_no_tests_locally(self):
        v, ssh, search, _ = self.one(["docs/notes.md"], ([], ""))
        self.assertEqual(v, "skipped no-tests")
        search.assert_called_once()
        ssh.assert_not_called()

    def test_a_doc_only_pr_with_a_hit_goes_to_the_host_with_the_test(self):
        v, ssh, _, _ = self.one(["docs/notes.md"], ([(MONTEST, "w")], ""))
        ssh.assert_called_once()
        self.assertIn(f"REFT=({MONTEST})", ssh.call_args.args[0])

    def test_a_failed_search_with_nothing_else_to_run_is_named_never_no_tests(self):
        v, ssh, _, err = self.one(["docs/notes.md"], ([], "git grep failed rc=2: x"))
        self.assertEqual(v, "skipped path-ref-failed")
        self.assertIn("path-ref: git grep failed rc=2: x", err)
        ssh.assert_not_called()

    def test_a_failed_search_beside_other_tests_still_runs_them_and_carries_the_halfskip(self):
        v, ssh, _, _ = self.one(["autobot-backend/some_script.py"], ([], "git grep failed rc=2: x"))
        ssh.assert_called_once()
        self.assertIn("@@HALFSKIP path-ref-failed", ssh.call_args.args[0])

    def test_a_skipped_name_is_reported_on_stderr(self):
        _, _, search, err = self.one(["docs/bad\nname.md", "docs/notes.md"], ([], ""))
        self.assertIn("not searched", err)
        self.assertEqual(search.call_args.args[2], ["notes.md"])

    def test_an_empty_file_list_never_searches_or_reaches_the_host(self):
        v, ssh, search, _ = self.one([], ([], ""))
        self.assertEqual(v, "skipped no-tests")
        search.assert_not_called()
        ssh.assert_not_called()


if __name__ == "__main__":
    unittest.main()
