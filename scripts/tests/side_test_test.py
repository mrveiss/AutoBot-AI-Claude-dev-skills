"""scripts/side-test (#98): argument and refusal logic with ssh/git mocked."""
import importlib.machinery, importlib.util, os, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "side-test")


def load():
    loader = importlib.machinery.SourceFileLoader("side_test", PATH)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("side_test", loader))
    loader.exec_module(mod)
    return mod


ST = load()
TRACKED = ["a/x.py", "a/x_test.py", "a/y.py", "a/test_z.py", "repo_tests/r_test.py", "d/one_test.py", "d/two_test.py"]
BOT = ST.BOT_EMAIL


class FakeGit(unittest.TestCase):
    def setUp(self):
        self.changed, self.log, self.ssh = [], [], []
        ST.git = self.git
        ST.subprocess.run = self.run_ssh
        os.environ.update(SIDE_TEST_HOST="h", SIDE_TEST_USER="u", SIDE_TEST_KEY="k", SIDE_TEST_OWNER_EMAIL="me@x")

    def git(self, wt, *a, check=True):
        if a[0] == "diff":
            return "\n".join(self.changed)
        if a[0] == "ls-files":
            return "\n".join(TRACKED)
        if a[0] == "log":
            return "\n".join(self.log)
        return "main"

    def run_ssh(self, *a, **k):
        self.ssh.append(a)
        return type("R", (), {"returncode": 0})()


class Targets(FakeGit):
    def test_no_args_and_no_changed_tests_is_refused(self):
        self.changed = ["README.md"]
        with self.assertRaisesRegex(ST.Refused, "full suite"):
            ST.resolve_targets(".", [], 25)

    def test_default_is_changed_tests_plus_sibling(self):
        self.changed = ["a/x.py", "a/y.py", "d/one_test.py"]
        self.assertEqual(ST.resolve_targets(".", [], 25), ["a/x_test.py", "d/one_test.py"])

    def test_explicit_repo_tests_file_is_allowed(self):
        self.assertEqual(ST.resolve_targets(".", ["repo_tests/r_test.py"], 25), ["repo_tests/r_test.py"])

    def test_repo_tests_directory_is_refused(self):
        for arg in ("repo_tests", "repo_tests/"):
            with self.assertRaisesRegex(ST.Refused, "directory target"):
                ST.resolve_targets(".", [arg], 25)

    def test_repo_tests_files_still_count_against_the_cap(self):
        with self.assertRaisesRegex(ST.Refused, "exceed"):
            ST.resolve_targets(".", ["repo_tests/r_test.py", "d/one_test.py"], 1)

    def test_directory_above_the_cap_is_refused(self):
        with self.assertRaisesRegex(ST.Refused, "exceed"):
            ST.resolve_targets(".", ["d"], 1)
        self.assertEqual(ST.resolve_targets(".", ["d"], 2), ["d/one_test.py", "d/two_test.py"])

    def test_unknown_target_is_refused(self):
        with self.assertRaisesRegex(ST.Refused, "no tracked test files"):
            ST.resolve_targets(".", ["nope_test.py"], 25)


class Authors(FakeGit):
    def test_owner_only_passes(self):
        self.log = ["a1|me@x|p1", "b2|ME@x|p1"]
        ST.check_authors(".")

    def test_foreign_author_refused(self):
        self.log = ["a1|me@x|p1", "c3|evil@y|p1"]
        with self.assertRaisesRegex(ST.Refused, "c3"):
            ST.check_authors(".")

    def test_bot_may_author_only_a_merge(self):
        self.log = [f"a1|{BOT}|p1 p2"]
        ST.check_authors(".")
        self.log = [f"a1|{BOT}|p1"]
        with self.assertRaises(ST.Refused):
            ST.check_authors(".")


class Config(FakeGit):
    def test_missing_ssh_env_is_refused(self):
        del os.environ["SIDE_TEST_HOST"]
        with self.assertRaisesRegex(ST.Refused, "SIDE_TEST_HOST"):
            ST.run(["."])

    def test_remote_script_times_out_and_names_files(self):
        s = ST.remote_script("r", "br", "abc", ["req.txt"], ["a/x_test.py"], 60)
        self.assertIn("timeout 60", s)
        self.assertIn("-m pytest -q", s)
        self.assertIn("a/x_test.py", s)

    def test_dry_run_never_calls_ssh(self):
        self.log, self.changed = [], ["a/x.py"]
        ST.req_hash = lambda wt, reqs: "h"
        self.assertEqual(ST.run([".", "--dry"]), 0)
        self.assertEqual(self.ssh, [])

    def test_branch_dir_is_sanitised(self):
        self.assertEqual(ST.branch_dir("."), "main")


if __name__ == "__main__":
    unittest.main()
