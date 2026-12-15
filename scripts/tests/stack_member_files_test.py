"""member_files (shared by --partial and --without): `--no-renames`, the recorded head, a failed diff is a die. Pure."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_mf", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_mf", loader))
loader.exec_module(SL)
ST = {"base": "b" * 40, "prs": [{"pr": 1, "head": "h1" * 20}, {"pr": 2, "head": "h2" * 20}]}


class MemberFiles(unittest.TestCase):
    def test_reads_the_three_dot_diff_with_no_renames(self):
        with mock.patch.object(SL, "git", return_value=(0, "a.py\nold.py\nnew.py\n", "")) as g:
            self.assertEqual(SL.member_files(ST), {1: {"a.py", "old.py", "new.py"}, 2: {"a.py", "old.py", "new.py"}})
        self.assertEqual(g.call_args_list[0].args, ("diff", "--no-renames", "--name-only", f"{'b' * 40}...{'h1' * 20}"))

    def test_a_failed_diff_dies_instead_of_returning_an_empty_set(self):
        with mock.patch.object(SL, "git", return_value=(128, "", "bad revision")):
            with self.assertRaises(SystemExit) as cm, mock.patch("sys.stderr"):
                SL.member_files(ST)
        self.assertEqual(cm.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
