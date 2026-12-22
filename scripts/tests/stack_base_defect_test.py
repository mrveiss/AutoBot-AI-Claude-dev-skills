"""stack-land treats a failure that recurs across stacks with different members as a base defect (#300): --build
admits only a fix stack (member PRs declaring `Fixes-base-defect: <id>`, and no other member) while its record is
open, naming the signature and the run ids; one record serves a signature; a green job in a completed stack run, or
a reasoned human clear, closes it. A red job of any kind refuses the land (red CI never merges)."""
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
        patches = [mock.patch.object(SL, "STATE", self.d), mock.patch.object(SL, "pc", lambda: FakePC())]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def red(self, sid, prs, run_id, created, jobs):
        st = stack(sid, prs, run_id, created)
        SL.save(st)
        return SL.note_base_defects(st, jobs)

    def records(self):
        return SL.base_defect_records()

    def two_stacks(self):
        self.red("s1", [1, 2], 111, "1", [job()])
        self.assertEqual(len(self.red("s2", [2, 3], 222, "2", [job()])), 1)
        return self.records()[0][0].name.removeprefix(".base-defect-")

    def declare(self, **bodies):
        def api(path, *extra):
            return 0, bodies.get(f"p{path.rsplit('/', 1)[1]}", ""), ""
        return mock.patch.object(SL, "gh_api", api)

    def refused(self, prs):
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()) as err:
            SL.refuse_base_defect(prs)
        self.assertEqual(cm.exception.code, 1)
        return err.getvalue()

    def test_a_non_fix_stack_is_refused_naming_signature_ids_and_runs(self):
        sid = self.two_stacks()
        with self.declare():
            text = self.refused([7, 8])
        for want in ("python-suite :: tests/test_x.py::test_a", "111", "222", sid, "Fixes-base-defect: <id>",
                     "--clear-base-defect"):
            self.assertIn(want, text)

    def test_a_fix_stack_is_admitted(self):
        sid = self.two_stacks()
        with self.declare(p8=f"Closes #1\n\nFixes-base-defect: {sid}\n"):
            SL.refuse_base_defect([8])

    def test_a_line_for_another_signature_does_not_admit(self):
        self.two_stacks()
        with self.declare(p8="Fixes-base-defect: 000000000000"):
            self.refused([8])

    def test_a_fix_stack_refuses_members_beside_the_declared_fix_naming_them(self):
        sid = self.two_stacks()
        with self.declare(p8=f"Fixes-base-defect: {sid}"):
            text = self.refused([8, 9, 10])
        self.assertIn("rejected members: ['#9', '#10']", text)
        self.assertIn("['#8']", text)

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

    def test_a_green_job_in_a_completed_run_clears_the_record(self):
        self.two_stacks()
        SL.clear_green_base_defects([(1, "python-suite", "failure"), (2, "other", "success")])
        self.assertEqual(len(self.records()), 1)          # red (or absent) job: still open
        SL.clear_green_base_defects([(1, "python-suite", "skipped")])
        self.assertEqual(len(self.records()), 1)          # skipped is not the job's own success
        SL.clear_green_base_defects([(1, "python-suite", "success")])
        self.assertEqual(self.records(), [])

    def test_manual_clear_refuses_without_a_reason(self):
        sid = self.two_stacks()
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            SL.cmd_clear_base_defect(sid, "  ")
        self.assertEqual(len(self.records()), 1)

    def test_manual_clear_logs_who_when_and_why(self):
        sid = self.two_stacks()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(SL.getpass, "getuser", lambda: "alice"):
            self.assertEqual(SL.cmd_clear_base_defect(sid, "fixed on main by hand"), 0)
        self.assertEqual(self.records(), [])
        self.assertRegex(out.getvalue(), r"cleared by alice at \d{4}-\d\d-\d\dT[\d:]+Z: fixed on main by hand")

    def test_no_script_or_function_but_the_cli_calls_the_clear(self):
        scripts = Path(PATH).parent
        hits = [(f.name, i) for f in scripts.iterdir() if f.is_file() and f.suffix in ("", ".py", ".sh")
                for i, l in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1)
                if "cmd_clear_base_defect(" in l or "clear-base-defect" in l]
        callers = [h for h in hits if h[0] != "stack-land"]
        self.assertEqual(callers, [], "an automated path must not clear a base defect")
        src = Path(PATH).read_text(encoding="utf-8")
        self.assertEqual(src.count("cmd_clear_base_defect("), 2)    # its definition and the one CLI dispatch

    def test_first_error_line_is_the_signature_of_a_job_with_no_test_id(self):
        log = "2026-12-21T20:00:01.1Z ##[group]x\n2026-12-21T20:00:02.1Z ImportError: cannot import name 'cfg' at 0x7f12ab34cd\n"
        err = SL.first_error_line(log)
        self.assertEqual(err, SL.first_error_line(log.replace("0x7f12ab34cd", "0x7f99ee00aa")))
        j = {"name": "imports", "conclusion": "failure", "cases": [], "first_error": err}
        self.assertEqual(SL.failure_signatures([j]), [f"imports :: {err}"])


class RedRefusesLand(unittest.TestCase):
    def land(self, concl):
        st = {"id": "s1", "tip": "t" * 40, "run_id": 7, "prs": []}
        with mock.patch.object(SL, "run_info", lambda s: ("completed", concl, st["tip"], "")), \
                mock.patch.object(SL, "context_problems", lambda head: []), \
                mock.patch.object(SL, "member_gates", lambda s, green=False: []), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                return SL.land_preconditions(st), err.getvalue()
            except SystemExit:
                return None, err.getvalue()

    def test_a_red_job_of_any_kind_refuses_the_land_even_when_required_checks_are_green(self):
        got, err = self.land("failure")
        self.assertIsNone(got)
        self.assertIn("run is completed/failure", err)

    def test_a_green_run_lands(self):
        self.assertEqual(self.land("success")[0], [])


if __name__ == "__main__":
    unittest.main()
