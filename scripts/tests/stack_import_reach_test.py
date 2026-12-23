"""stack-land --partial attribution through the failing test's import closure (#279). A test no member changes is
attributed to the ONE member whose changed modules main's selector says reach it; two or more members, none, a
repo_tests guard, FULL, any selector error or timeout leave it unattributed. The selector and its modules come from
origin/main's tree, the tip's files are data: nothing of the tip is ever executed (marker test)."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import ast, importlib.machinery, importlib.util, io, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("sl_reach", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_reach", ld))
ld.exec_module(SL)

BE = "autobot-backend"
FACTORY, INDEXER = f"{BE}/utils/singleton_factory.py", f"{BE}/code_analysis/code_indexer.py"
PROV = f"{BE}/services/knowledge/code_graph_provenance_test.py"
OTHER = f"{BE}/api/other.py"
FILES = {23528: {FACTORY, INDEXER}, 23600: {OTHER}}      # the 1105 case: #23528 changes the factory and the indexer
TREE = frozenset(FILES[23528] | FILES[23600] | {PROV, f"{BE}/services/other_test.py", "repo_tests/guard_test.py"})


def res_of(test_path):
    """One failing case whose log prints `test_path` (no member changes it)."""
    return {"fails": [f"{test_path}::test_it - AssertionError"], "ptail": [], "atail": [], "fblk": [],
            "blocks": [{"name": "test_it", "lines": [f"{test_path}:12: in test_it", "E   boom"]}], "extra": [],
            "lint": []}


def selections(sel, problem=""):
    return mock.patch.object(SL, "reach_selections", return_value=(sel, problem))


def cases(test_path, sel, problem="", files=FILES):
    with selections(sel, problem):
        reach = SL.tip_reach({"tip": "t"}, files)
        return SL.attribute_cases(res_of(test_path), files, TREE, None, reach)


class Attribution(unittest.TestCase):
    def test_one_member_reached_attributes_the_test_to_it(self):             # AC1
        got = cases(PROV, {23528: {PROV}, 23600: set()})
        self.assertEqual(got[0]["who"], {23528: sorted(FILES[23528])})
        self.assertEqual(got[0]["why"], "")

    def test_two_members_reached_is_unattributed_and_names_both(self):       # AC2
        got = cases(PROV, {23528: {PROV}, 23600: {PROV}})
        self.assertEqual(got[0]["who"], {})
        self.assertIn("#23528, #23600", got[0]["why"])
        job = {"name": "j", "conclusion": "failure", "who": {23600: [OTHER]}, "gap": "", "cases": got}
        why = SL.case_refusal([job])
        self.assertIn("unattributed failure case(s)", why)
        self.assertIn("#23528, #23600", why)

    def test_1105_replay_the_unchanged_provenance_test_blames_23528_only(self):  # AC3
        tree_log = res_of("services/knowledge/code_graph_provenance_test.py")   # printed relative to autobot-backend
        with selections({23528: {PROV}, 23600: set()}):
            reach = SL.tip_reach({"tip": "t"}, FILES)
            got = SL.attribute_cases(tree_log, FILES, TREE, None, reach)
        job = {"name": "python-suite", "conclusion": "failure", "gap": "", "cases": got,
               "who": {pr: fl for c in got for pr, fl in c["who"].items()}}
        why, culprits, landable = SL.partial_plan([23528, 23600], FILES, [job])
        self.assertEqual((why, culprits, landable), ("", [23528], [23600]))

    def test_no_member_reaching_the_test_stays_unattributed(self):
        got = cases(PROV, {23528: set(), 23600: set()})
        self.assertEqual(got[0]["who"], {})
        self.assertIn("reached by no member", got[0]["why"])

    def test_a_guard_test_is_never_attributed_by_closure(self):
        got = cases("repo_tests/guard_test.py", {23528: {"repo_tests/guard_test.py"}})
        self.assertEqual(got[0]["who"], {})
        self.assertIn("repo_tests guard", got[0]["why"])

    def test_a_member_file_named_by_the_log_wins_without_asking_the_selector(self):
        with mock.patch.object(SL, "reach_selections", side_effect=AssertionError("asked")):
            reach = SL.tip_reach({"tip": "t"}, FILES)
            got = SL.attribute_cases(res_of(OTHER), FILES, TREE, None, reach)
        self.assertEqual(sorted(got[0]["who"]), [23600])

    def test_no_reach_callable_is_the_old_behaviour(self):
        got = SL.attribute_cases(res_of(PROV), FILES, TREE, None)
        self.assertEqual((got[0]["who"], got[0]["why"]), ({}, ""))


class FailClosed(unittest.TestCase):
    def test_a_selector_problem_is_unattributed(self):
        got = cases(PROV, {}, "import closure unreadable: OSError: selector exited 1")
        self.assertEqual(got[0]["who"], {})
        self.assertIn("import closure unreadable", got[0]["why"])

    def run_selections(self):
        with mock.patch.object(SL, "reach_export"), mock.patch.object(SL, "reach_git_index"), \
                mock.patch.object(SL, "REACH_PYTHON", "python3"):
            return SL.reach_selections({"tip": "t"}, FILES)

    def test_a_selector_timeout_is_a_problem_never_an_answer(self):
        with mock.patch.object(SL, "regen_exec", return_value=(None, "")):
            sel, why = self.run_selections()
        self.assertEqual(sel, {})
        self.assertIn("timed out", why)

    def test_a_selector_error_exit_is_a_problem(self):
        with mock.patch.object(SL, "regen_exec", return_value=(1, "boom")):
            sel, why = self.run_selections()
        self.assertEqual((sel, "exited 1" in why), ({}, True))

    def test_a_full_answer_is_a_problem(self):
        with mock.patch.object(SL, "regen_exec", return_value=(0, "")), \
                mock.patch.object(SL, "regen_read", return_value=b"FULL\n"):
            sel, why = self.run_selections()
        self.assertEqual(sel, {})
        self.assertIn("FULL", why)

    def test_a_failed_export_is_a_problem(self):
        with mock.patch.object(SL, "reach_export", side_effect=OSError("git archive failed")):
            sel, why = SL.reach_selections({"tip": "t"}, FILES)
        self.assertEqual((sel, "git archive failed" in why), ({}, True))

    def test_the_unreadable_closure_of_one_member_unattributes_every_member(self):
        got = cases(PROV, {}, "import closure unreadable: TimeoutExpired")
        self.assertEqual(got[0]["who"], {})

    def test_no_tip_is_a_problem(self):
        self.assertEqual(SL.reach_selections({}, FILES)[0], {})


class Interpreter(unittest.TestCase):
    def test_a_missing_interpreter_is_unattributed_with_one_named_warning(self):
        with tempfile.TemporaryDirectory() as main:
            (Path(main) / ".python-version").write_text("3.99\n", encoding="utf-8")
            with mock.patch.object(SL, "REACH_PYTHON", ""), mock.patch.object(SL.shutil, "which", return_value=None), \
                    mock.patch.object(SL, "REACH_WARNED", set()), mock.patch.object(sys, "stderr", io.StringIO()) as err:
                for _ in range(2):
                    with self.assertRaises(OSError) as ctx:
                        SL.reach_interpreter(main)
        self.assertIn("python3.99", str(ctx.exception))
        self.assertEqual(err.getvalue().count("WARNING: import-closure attribution disabled"), 1)

    def test_no_python3_fallback_reaches_the_selector(self):
        with mock.patch.object(SL, "REACH_PYTHON", ""), mock.patch.object(SL.shutil, "which", return_value=None), \
                mock.patch.object(SL, "REACH_WARNED", set()), mock.patch.object(sys, "stderr", io.StringIO()), \
                mock.patch.object(SL, "reach_export"), mock.patch.object(SL, "reach_git_index"), \
                mock.patch.object(SL, "regen_exec") as run:
            with mock.patch.object(SL, "reach_interpreter", wraps=SL.reach_interpreter):
                with tempfile.TemporaryDirectory() as main:
                    (Path(main) / ".python-version").write_text("3.99\n", encoding="utf-8")
                    with self.assertRaises(OSError):
                        SL.reach_run(main, main, {"a.py"}, main)
        run.assert_not_called()


class Wiring(unittest.TestCase):
    def test_attributed_jobs_threads_reach_into_the_cases(self):
        log = "".join(f"2026-12-15T10:00:01Z {l}\n" for l in [
            "##[group]Run python3 -m pytest", "##[endgroup]", "=== FAILURES ===", "___ test_it ___",
            f"{PROV}:12: in test_it", "E   boom", "=== short test summary info ===",
            "=== 1 failed, 9 passed in 5.00s ===", "##[error]Process completed with exit code 1.", "Post job cleanup."])
        with selections({23528: {PROV}, 23600: set()}), mock.patch.object(SL, "fetch_job_log", return_value=(0, log)):
            reach = SL.tip_reach({"tip": "t"}, FILES)
            job = SL.attributed_jobs([(5, "python-suite", "failure")], FILES, None, TREE, None, reach)[0]
        self.assertEqual(sorted(job["who"]), [23528])

    def test_every_production_call_site_passes_tip_reach(self):
        tree = ast.parse((SCRIPTS / "stack-land").read_text(encoding="utf-8"))
        sites = [(f.name, [ast.unparse(a) for a in c.args][-1])
                 for f in tree.body if isinstance(f, ast.FunctionDef)
                 for c in ast.walk(f) if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "attributed_jobs"]
        self.assertEqual(sorted(sites), [(name, "tip_reach(st, files)") for name in
                                         ("attribute_red_stack", "observe_run", "satellite_excuse")])


class Isolation(unittest.TestCase):
    """Real git + real subprocess; the selector is a stub in the fake origin/main (never AutoBot's code)."""
    STUB = ("import json, runpy, subprocess, sys, tools, autobot_shared\n"    # each tip shadow would fire if on sys.path
            
            "files = [f for f in open(sys.argv[sys.argv.index('--files-from') + 1], 'rb').read().decode().split('\\0') if f]\n"
            "import os\n"
            "tracked = subprocess.run(['git', 'ls-files'], capture_output=True, text=True).stdout.split()\n"
            "files = [f for f in files if os.path.exists(f) and f in tracked]\n"
            "mods = {f.rsplit('/', 1)[-1][:-3] for f in files if f.endswith('.py')}\n"
            "def hit(t):\n"
            "    text = open(t).read()\n"
            "    return any('import ' + m in text for m in mods) or any(f in text for f in files)\n"
            "print('\\n'.join(t for t in tracked if t.endswith('_test.py') and hit(t)))\n")

    def git(self, root, *a):
        subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                       capture_output=True)

    def put(self, root, rel, text):
        p = Path(root) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def make_repo(self, root, marker, hide=False, odd_name=None):
        self.git(root, "init", "-q")
        self.put(root, ".python-version", "3.10\n")
        self.put(root, "pipeline-scripts/targeted_tests.py", self.STUB)
        self.put(root, "autobot_shared/__init__.py", "")
        self.put(root, "tools/__init__.py", "")
        self.put(root, "pytest.ini", "[pytest]\n")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", "main")
        self.git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
        trap = f"open({str(marker)!r}, 'w').write('ran')\n"
        self.put(root, "pipeline-scripts/targeted_tests.py", trap)       # the TIP's selector: must never run
        for shadow in ("json.py", "runpy.py", "sitecustomize.py", "autobot_shared/__init__.py", "tools/__init__.py"):
            self.put(root, shadow, trap)
        self.put(root, "services/a_test.py", "import singleton_factory\n")
        self.put(root, "services/b_test.py", "import unrelated\n")
        self.put(root, "singleton_factory.py", "X = 1\n")
        self.put(root, "config/x.yaml", "k: v\n")
        self.put(root, "services/c_test.py", "PATH = 'config/x.yaml'\n  # import singleton_factory\n")
        if hide:        # the tip's own rules hide B's file from `git add -A` and from `git archive`
            self.put(root, ".gitignore", "config/x.yaml\n")
            self.put(root, ".gitattributes", "config/x.yaml export-ignore\n")
        if odd_name:
            (Path(root) / odd_name).write_bytes(b"X = 1\n")
        self.git(root, "add", "-f", "-A")
        self.git(root, "commit", "-qm", "tip")
        return subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()

    def test_the_tips_code_never_executes_and_main_selects_over_the_tips_files(self):
        with tempfile.TemporaryDirectory() as base:
            root, marker, scratch_tmp = Path(base) / "scratch", Path(base) / "marker", Path(base) / "tmp"
            root.mkdir(), scratch_tmp.mkdir()
            tip = self.make_repo(root, marker)
            with mock.patch.object(SL, "SCRATCH", root), mock.patch.object(SL, "REACH_PYTHON", sys.executable), \
                    mock.patch.object(tempfile, "tempdir", str(scratch_tmp)):
                sel, why = SL.reach_selections({"tip": tip}, {1: {"singleton_factory.py"}, 2: {"docs/x.md"}})
            self.assertEqual(why, "")
            self.assertEqual(sel, {1: {"services/a_test.py", "services/c_test.py"}, 2: set()})   # main's stub
            self.assertFalse(marker.exists(), "the tip's code ran")
            self.assertEqual(list(scratch_tmp.iterdir()), [], "temp trees left behind")

    def run_scenario(self, members, cap=None, hide=False, odd_name=None):
        with tempfile.TemporaryDirectory() as base:
            root, marker = Path(base) / "scratch", Path(base) / "marker"
            root.mkdir()
            tip = self.make_repo(root, marker, hide, odd_name)
            with mock.patch.object(SL, "SCRATCH", root), mock.patch.object(SL, "REACH_PYTHON", sys.executable):
                with mock.patch.object(SL, "REACH_TIP_MAX_BYTES", cap if cap is not None else SL.REACH_TIP_MAX_BYTES):
                    sel, why = SL.reach_selections({"tip": tip}, members)
                    reach = SL.tip_reach({"tip": tip}, members)
                    return sel, why, reach("services/c_test.py")

    def test_a_member_changing_only_a_yaml_the_test_references_is_not_hidden(self):
        members = {1: {"singleton_factory.py"}, 2: {"config/x.yaml"}}      # A (py) and B (yaml): both reach c_test
        sel, why, (who, note) = self.run_scenario(members)
        self.assertEqual(why, "")
        self.assertEqual((sel[1] & sel[2]), {"services/c_test.py"})
        self.assertEqual(who, {})
        self.assertIn("#1, #2", note)                                         # never "A only"

    def test_a_tip_gitignore_and_export_ignore_cannot_hide_a_member_file(self):
        members = {1: {"singleton_factory.py"}, 2: {"config/x.yaml"}}
        sel, why, (who, note) = self.run_scenario(members, hide=True)
        self.assertEqual(why, "")
        self.assertEqual((sel[1] & sel[2]), {"services/c_test.py"})
        self.assertEqual(who, {})
        self.assertIn("#1, #2", note)

    def test_a_non_utf8_file_name_is_unattributed_not_a_crash(self):
        odd = os.fsdecode(b"bad\xff_test.py")
        sel, why, (who, note) = self.run_scenario({1: {odd, "singleton_factory.py"}}, odd_name=odd)
        self.assertEqual((sel, who), ({}, {}))
        self.assertIn("import closure unreadable", note)

    def test_an_unencodable_name_never_escapes_reach_selections(self):
        with mock.patch.object(SL, "reach_export"), mock.patch.object(SL, "reach_git_index"), \
                mock.patch.object(SL, "reach_run", side_effect=UnicodeEncodeError("utf-8", "x", 0, 1, "bad")):
            sel, why = SL.reach_selections({"tip": "t"}, FILES)
        self.assertEqual(sel, {})
        self.assertIn("UnicodeEncodeError", why)

    def test_a_tip_over_the_size_cap_is_unattributed(self):
        sel, why, (who, note) = self.run_scenario({1: {"singleton_factory.py"}}, cap=1)
        self.assertEqual((sel, who), ({}, {}))
        self.assertIn("STACK_LAND_REACH_MAX_BYTES", note)


if __name__ == "__main__":
    unittest.main()
