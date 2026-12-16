"""stack-land --precheck-targeted selects the test files that NAME a changed file (#238): the fixed-string grep the host
runs, executed here on a fixture git tree, names why each extra test was selected, never selects a non-test file, and
never lets a broad name push the selection over its cap."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, os, re, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("sl_path_refs", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_path_refs", loader))
loader.exec_module(SL)
MON = "autobot-infrastructure/shared/scripts/monitoring/start_monitoring.py"
FILES = {
    "repo_tests/infra_monitoring_import_path_15643_test.py": "p = ROOT / 'monitoring' / 'start_monitoring.py'\n",
    "repo_tests/unrelated_test.py": "import json\n",
    "repo_tests/test_generic_init.py": "open('pkg/__init__.py')\nopen('other/__init__.py')\n",
    "repo_tests/conftest.py": "# names start_monitoring.py but is not a test file\n",
    "autobot-backend/tests/test_names_script.py": "import gen_frontend_types\nGEN = 'gen_frontend_types.py'\n",
    "autobot-backend/tests/helper_data.py": "start_monitoring.py gen_frontend_types.py\n",
    "tools/helper.py": "start_monitoring.py\n",
    "docs/notes.md": "see start_monitoring.py\n",
    "tests_not/x_test.py": "start_monitoring.py\n",
}


class PathRefs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for rel, text in FILES.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text, encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        for cmd in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", str(self.root), *cmd], env=self.env, check=True, capture_output=True)

    def select(self, files, initial=("a_test.py",)):
        """(SEL, WHY lines, WARN lines) of the remote fragment run on the fixture tree, as the host runs it."""
        script = (f'set -u; BT=$(mktemp -d); trap \'rm -rf "$BT"\' EXIT; SEL=({" ".join(initial)})\n'
                  + SL.path_ref_script(SL.path_ref_needles(files)) + 'printf "SEL %s\\n" "${SEL[@]}"\n')
        out = subprocess.run(["bash", "-c", script], cwd=self.root, env=self.env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.splitlines()
        return ([l[4:] for l in lines if l.startswith("SEL ")], [l for l in lines if l.startswith("@@WHY ")],
                [l for l in lines if l.startswith("@@WARN ")])

    def test_a_changed_script_selects_the_test_that_names_it_by_path_and_says_why(self):
        sel, why, _ = self.select([MON])
        self.assertIn("repo_tests/infra_monitoring_import_path_15643_test.py", sel)
        self.assertIn("@@WHY repo_tests/infra_monitoring_import_path_15643_test.py names start_monitoring.py", why)
        self.assertIn("a_test.py", sel)

    def test_a_test_under_a_tests_directory_is_selected_too(self):
        sel, _, _ = self.select(["autobot-infrastructure/shared/scripts/gen_frontend_types.py"])
        self.assertIn("autobot-backend/tests/test_names_script.py", sel)

    def test_a_basename_in_a_non_test_file_pulls_nothing_in(self):
        sel, why, _ = self.select([MON])
        for non_test in ("tools/helper.py", "docs/notes.md", "repo_tests/conftest.py", "tests_not/x_test.py",
                         "autobot-backend/tests/helper_data.py"):
            self.assertNotIn(non_test, sel)
            self.assertFalse([w for w in why if non_test in w], non_test)
        self.assertNotIn("repo_tests/unrelated_test.py", sel)

    def test_a_generic_or_short_name_is_matched_by_its_full_path_only(self):
        self.assertEqual(SL.path_ref_needles(["pkg/__init__.py", "x/a.py", "docs/n.md", "docs/notes.md"]),
                         ["pkg/__init__.py", "x/a.py", "docs/n.md", "notes.md"])
        sel, why, _ = self.select(["pkg/__init__.py"])
        self.assertEqual([w for w in why], ["@@WHY repo_tests/test_generic_init.py names pkg/__init__.py"])
        self.assertIn("repo_tests/test_generic_init.py", sel)

    def test_a_changed_test_file_and_a_test_already_selected_add_nothing(self):
        self.assertEqual(SL.path_ref_needles(["repo_tests/x_test.py", "a/test_b.py"]), [])
        self.assertEqual(SL.path_ref_script([]), "")
        sel, why, _ = self.select([MON], initial=["repo_tests/infra_monitoring_import_path_15643_test.py"])
        self.assertEqual((sel, why), (["repo_tests/infra_monitoring_import_path_15643_test.py"], []))

    def test_more_extras_than_the_cap_are_named_in_a_warning_and_not_added(self):
        with mock.patch.object(SL, "TARGETED_REF_MAX", 1):
            sel, _, warn = self.select([MON, "autobot-infrastructure/shared/scripts/gen_frontend_types.py"])
        self.assertEqual(sel, ["a_test.py"])
        self.assertTrue(warn and "path-ref: 2 tests name a changed file, over 1" in warn[0], warn)

    def test_the_whole_script_stays_valid_bash_with_the_fragment_in_it(self):
        script = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40, needles=[MON.rsplit("/", 1)[-1]])
        self.assertIn("git grep", script)
        self.assertEqual(subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True).returncode, 0)
        self.assertNotIn("git grep", SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40))

    def test_the_report_prints_each_why_once(self):
        out = "@@WHY repo_tests/x_test.py names old_name.py\n@@WHY repo_tests/x_test.py names old_name.py\n"
        with mock.patch("builtins.print") as pr:
            SL.report_targeted(5, out, "pass", [])
        lines = [c.args[0] for c in pr.call_args_list]
        self.assertEqual(lines, ["#5 selected by name: repo_tests/x_test.py names old_name.py"])


if __name__ == "__main__":
    unittest.main()
