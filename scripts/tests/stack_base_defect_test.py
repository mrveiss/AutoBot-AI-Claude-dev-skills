"""stack-land treats a failure that recurs across stacks with different members as a base defect (#300): --build
refuses a new stack while its record is open (naming the signature and the run ids), one record serves a signature,
and a red stack lands on the base's required checks alone (a red non-required job is reported, blocks nothing)."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_base_defect", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_base_defect", loader))
loader.exec_module(SL)


def stack(sid, prs, run_id, created):
    return {"id": sid, "prs": [{"pr": n, "head": f"h{n}"} for n in prs], "run_id": run_id, "created": created,
            "tip": "tip" + sid, "landed": []}


def job(case="tests/test_x.py::test_a", name="python-suite"):
    return {"name": name, "conclusion": "failure", "who": {}, "gap": "", "cases": [{"name": case, "who": {}, "slug": {}}]}


class FakePC:
    def write_atomic(self, path, text):
        Path(path).write_text(text, encoding="utf-8")


class BaseDefect(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.main_green = ""         # main_ci_why: "" = green at the base tip
        patches = [mock.patch.object(SL, "STATE", self.d), mock.patch.object(SL, "pc", lambda: FakePC()),
                   mock.patch.object(SL, "main_ci_why", lambda sha: self.main_green)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def red(self, sid, prs, run_id, created, jobs):
        st = stack(sid, prs, run_id, created)
        SL.save(st)
        return SL.note_base_defects(st, jobs)

    def records(self):
        return SL.base_defect_records()

    def test_same_failure_on_two_stacks_with_different_members_refuses_the_third_build(self):
        self.assertEqual(self.red("s1", [1, 2], 111, "1", [job()]), [])
        self.assertEqual(len(self.red("s2", [2, 3], 222, "2", [job()])), 1)
        self.main_green = "main red"
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()) as err:
            SL.refuse_base_defect("b" * 40)
        self.assertEqual(cm.exception.code, 1)
        text = err.getvalue()
        self.assertIn("python-suite :: tests/test_x.py::test_a", text)
        self.assertIn("111", text)
        self.assertIn("222", text)

    def test_same_members_is_a_rebuild_not_a_base_defect(self):
        self.red("s1", [1, 2], 111, "1", [job()])
        self.assertEqual(self.red("s2", [1, 2], 222, "2", [job()]), [])
        self.assertEqual(self.records(), [])

    def test_a_different_failure_is_no_recurrence(self):
        self.red("s1", [1], 111, "1", [job("tests/test_x.py::test_a")])
        self.assertEqual(self.red("s2", [2], 222, "2", [job("tests/test_y.py::test_b")]), [])

    def test_one_record_per_signature_reused_on_recurrence(self):
        self.red("s1", [1], 111, "1", [job()])
        self.red("s2", [2], 222, "2", [job()])
        self.red("s3", [3], 333, "3", [job()])
        recs = self.records()
        self.assertEqual(len(recs), 1)
        self.assertEqual([r["run_id"] for r in recs[0][1]["runs"]], [111, 222, 333])

    def test_record_clears_when_the_base_tip_is_green_and_build_proceeds(self):
        self.red("s1", [1], 111, "1", [job()])
        self.red("s2", [2], 222, "2", [job()])
        self.main_green = ""
        SL.refuse_base_defect("b" * 40)
        self.assertEqual(self.records(), [])

    def test_first_error_line_is_the_signature_of_a_job_with_no_test_id(self):
        log = "2026-12-21T20:00:01.1Z ##[group]x\n2026-12-21T20:00:02.1Z ImportError: cannot import name 'cfg' at 0x7f12ab34cd\n"
        err = SL.first_error_line(log)
        self.assertEqual(err, SL.first_error_line(log.replace("0x7f12ab34cd", "0x7f99ee00aa")))
        j = {"name": "imports", "conclusion": "failure", "cases": [], "first_error": err}
        self.assertEqual(SL.failure_signatures([j]), [f"imports :: {err}"])


class RequiredOnly(unittest.TestCase):
    def verdict(self, bad):
        st = {"id": "s1", "tip": "t" * 40, "run_id": 7}
        err = io.StringIO()
        with mock.patch.object(SL, "context_problems", lambda head: bad), \
                mock.patch.object(SL, "failing_jobs", lambda rid: ["optional-scan [failure]"]), \
                contextlib.redirect_stderr(err):
            SL.required_only_verdict(st, "failure")
        return err.getvalue()

    def test_red_non_required_job_is_reported_and_blocks_nothing(self):
        out = self.verdict([])
        self.assertIn("non-required job red, blocks no member: optional-scan [failure]", out)

    def test_red_required_check_refuses_the_land(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as err:
            SL_verdict_red = mock.patch.object(SL, "context_problems", lambda head: ["AutoBot CI/CD Pipeline:failure"])
            with SL_verdict_red:
                SL.required_only_verdict({"id": "s1", "tip": "t" * 40, "run_id": 7}, "failure")
        self.assertIn("required checks not green", err.getvalue())

    def test_land_preconditions_judges_a_red_run_on_required_checks(self):
        st = {"id": "s1", "tip": "t" * 40, "run_id": 7, "prs": []}
        with mock.patch.object(SL, "run_info", lambda s: ("completed", "failure", st["tip"], "")), \
                mock.patch.object(SL, "context_problems", lambda head: []), \
                mock.patch.object(SL, "failing_jobs", lambda rid: ["optional-scan [failure]"]), \
                mock.patch.object(SL, "member_gates", lambda s, green=False: []), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(SL.land_preconditions(st), [])


if __name__ == "__main__":
    unittest.main()
