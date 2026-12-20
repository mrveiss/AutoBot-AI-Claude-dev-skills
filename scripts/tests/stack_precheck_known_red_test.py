"""#267: a member head that already failed the targeted pre-check is not run again (SKIPPED line, same head only)."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, io, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_red_t", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_red_t", loader))
loader.exec_module(SL)


class PC:
    def write_atomic(self, path, text):
        Path(path).write_text(text, encoding="utf-8")


class KnownRed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.head, self.ran = "dd2ec950e" + "0" * 31, []
        patches = {"PRECHECK_RED_FILE": Path(self.tmp.name) / "precheck-red.json", "STATE": Path(self.tmp.name),
                   "_PC": [PC()], "pr_facts": lambda n: {"headRefOid": self.head},
                   "precheck_env": lambda: ([], []), "precheck_hosts": lambda: [("u", "h", "k")],
                   "targeted_one": self.targeted_one}
        for k, v in patches.items():
            p = mock.patch.object(SL, k, v)
            p.start()
            self.addCleanup(p.stop)

    def targeted_one(self, n):
        self.ran.append(n)
        return "fail repo_tests/x_test.py::t"

    def run_it(self):
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            return SL.targeted_run([5]), out.getvalue()

    def test_the_same_head_is_not_pre_checked_twice(self):
        self.assertEqual(self.run_it()[0][5], "fail repo_tests/x_test.py::t")
        res, out = self.run_it()
        self.assertEqual(self.ran, [5])                              # the second call never reached the host
        self.assertTrue(res[5].startswith("fail known-red dd2ec950e"))
        self.assertIn("SKIPPED #5: head dd2ec950e already failed", out)
        self.assertIn("precheck-red.json", out)

    def test_a_new_head_is_run_again(self):
        self.run_it()
        self.head = "e" * 40
        self.run_it()
        self.assertEqual(self.ran, [5, 5])

    def test_a_passing_or_skipped_member_is_never_recorded(self):
        SL.targeted_one = lambda n: "pass"
        self.run_it()
        self.assertEqual(SL.precheck_red_read(), {})

    def test_an_old_record_expires(self):
        SL.precheck_red_record(self.head, 5, "fail x")
        with mock.patch.object(SL, "PRECHECK_RED_TTL_H", -1):
            self.assertEqual(SL.precheck_red_read(), {})


if __name__ == "__main__":
    unittest.main()
