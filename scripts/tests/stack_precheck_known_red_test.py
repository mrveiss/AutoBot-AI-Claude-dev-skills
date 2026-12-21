"""#267: a head+merge tree that already failed a named test is not pre-checked again by a --build (SKIPPED line)."""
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
        self.head, self.merge, self.ran = "dd2ec950e" + "0" * 31, "m" * 40, []
        self.verdict = "fail repo_tests/x_test.py::t"
        SL.EJECTIONS.clear()
        self.addCleanup(SL.EJECTIONS.clear)
        patches = {"PRECHECK_RED_FILE": Path(self.tmp.name) / "precheck-red.json", "STATE": Path(self.tmp.name),
                   "_PC": [PC()], "pr_merge_info": lambda n: (self.merge, self.head, ""),
                   "precheck_env": lambda: ([], []), "precheck_hosts": lambda: [("u", "h", "k")],
                   "targeted_one": self.targeted_one}
        for k, v in patches.items():
            p = mock.patch.object(SL, k, v)
            p.start()
            self.addCleanup(p.stop)

    def targeted_one(self, n):
        self.ran.append(n)
        SL.TESTED[n] = (self.head, self.merge)
        SL.EJECTIONS[n] = {"verdict": self.verdict, "block": [], "evidence": "/ev/5-abc", "tags": ["5-abc"]}
        return self.verdict

    def run_it(self, build=True):
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            return SL.targeted_run([5], skip_known_red=build), out.getvalue()

    def test_the_same_head_is_not_pre_checked_twice(self):
        self.assertEqual(self.run_it()[0][5], "fail repo_tests/x_test.py::t")
        res, out = self.run_it()
        self.assertEqual(self.ran, [5])                              # the second call never reached the host
        self.assertTrue(res[5].startswith("fail known-red dd2ec950e"))
        self.assertIn("SKIPPED #5: head dd2ec950e already failed", out)
        self.assertIn("precheck-red.json", out)
        self.assertIn("5-abc /ev/5-abc", out)                        # the evidence tag and path are on the line
        self.assertEqual(SL.EJECTIONS[5]["evidence"], "/ev/5-abc")   # and the skip is an ejection entry

    def test_a_standalone_precheck_targeted_always_runs_the_tests(self):
        self.run_it(build=False)
        self.run_it(build=False)
        self.assertEqual(self.ran, [5, 5])

    def test_a_new_merge_sha_on_the_same_head_is_run_again(self):
        self.run_it()
        self.merge = "n" * 40
        self.run_it()
        self.assertEqual(self.ran, [5, 5])

    def test_only_a_named_test_failure_is_recorded(self):
        for v in ("fail timeout", "fail rc=2", "fail npm install failed", "fail repo_tests:rc=3"):
            self.verdict = v
            self.run_it()
        self.assertEqual(SL.precheck_red_read(), {})
        self.verdict = "fail web/a.spec.ts > does it"
        self.run_it()
        self.assertEqual(len(SL.precheck_red_read()), 1)

    def test_the_record_uses_the_merge_the_tests_ran_on_and_asks_github_for_nothing(self):
        with mock.patch.object(SL, "pr_merge_info", side_effect=AssertionError("re-read")):
            self.run_it(build=False)
        self.assertEqual(list(SL.precheck_red_read()), [f"{self.head}:{self.merge[:12]}"])

    def test_a_verdict_that_is_not_attributed_never_reaches_github(self):
        SL.TESTED[5] = (self.head, self.merge)
        with mock.patch.object(SL, "pr_merge_info", side_effect=AssertionError("asked")):
            SL.precheck_red_record(5, "fail timeout")
            SL.precheck_red_record(5, "fail known-red abc: a.py::t")

    def test_a_failed_record_write_warns_and_keeps_the_verdict(self):
        class Full(PC):
            def write_atomic(self, path, text):
                raise OSError("disk full")
        with mock.patch.object(SL, "_PC", [Full()]), mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            res, _ = self.run_it(build=False)
        self.assertEqual(res[5], "fail repo_tests/x_test.py::t")
        self.assertIn("known-red record was not written", err.getvalue())

    def test_a_non_dict_record_file_reads_as_none(self):
        SL.PRECHECK_RED_FILE.write_text("[1, 2]", encoding="utf-8")
        self.assertEqual(SL.precheck_red_read(), {})

    def test_a_new_head_is_run_again(self):
        self.run_it()
        self.head = "e" * 40
        self.run_it()
        self.assertEqual(self.ran, [5, 5])

    def test_a_passing_or_skipped_member_is_never_recorded(self):
        self.verdict = "pass"
        self.run_it()
        self.assertEqual(SL.precheck_red_read(), {})

    def test_an_old_record_expires(self):
        SL.precheck_red_record(5, "fail a.py::x")
        with mock.patch.object(SL, "PRECHECK_RED_TTL_H", -1):
            self.assertEqual(SL.precheck_red_read(), {})


if __name__ == "__main__":
    unittest.main()
