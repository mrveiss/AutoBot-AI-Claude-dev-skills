"""The unattributed-signal gate of `--land --partial` (#329, residuals #335): any completed attempt that is not green
keeps the last red attempt's signal, an observation of another run never refuses, the refusal holds across the
rerun-once path, and unreadable job rows on a completed red run refuse fail closed (a named reason)."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, json, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_signal_gate", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_signal_gate", loader))
loader.exec_module(SL)
RED_ROWS = [("1", "x-gate", "failure")]
GREEN_ROWS = [("1", "x-gate", "success")]
UNATTRIBUTED_JOB = {"name": "x-gate", "conclusion": "failure", "who": {}, "gap": "", "cases": [], "first_error": "boom"}


class FakePC:
    def write_atomic(self, path, text):
        Path(path).write_text(text, encoding="utf-8")


class Gate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        _sandbox.fake_ledger(self, SL)
        self.run = ("completed", "failure", "1")
        self.rows = RED_ROWS
        patches = [mock.patch.object(SL, "STATE", self.d), mock.patch.object(SL, "pc", lambda: FakePC()),
                   mock.patch.object(SL, "ensure_scratch", lambda: None), mock.patch.object(SL, "member_files", lambda st: {}),
                   mock.patch.object(SL, "stack_graph", lambda st: None), mock.patch.object(SL, "tip_files", lambda st: set()),
                   mock.patch.object(SL, "tip_defines", lambda st, f: None), mock.patch.object(SL, "tip_reach", lambda st, f: None),
                   mock.patch.object(SL, "attributed_jobs", lambda *a, **k: [dict(UNATTRIBUTED_JOB)]),
                   mock.patch.object(SL, "observed_rows", lambda st: self.rows), mock.patch.object(SL, "gh_api", self.gh_api)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(SL.dry().DRY.__setitem__, 0, False)
        self.st = {"id": "s1", "run_id": 5, "prs": [{"pr": 7, "head": "h7"}], "tip": "t", "created": "1", "landed": []}
        SL.save(self.st)

    def gh_api(self, *args):
        status, concl, attempt = self.run
        return 0, f"{status}\t{concl}\tsha\turl\t{attempt}", ""

    def write_obs(self, run_id, unattributed):
        SL.pc().write_atomic(self.d / SL.BASE_OBS_FILE.format("s1"), json.dumps(
            {"id": "s1", "created": "1", "run_id": run_id, "attempt": "1", "green": [], "sigs": [], "unattributed": unattributed}))

    def refusal(self):
        """The refusal reason of refuse_unattributed_signal for self.st, None when it did not refuse (SystemExit as a value)."""
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                SL.refuse_unattributed_signal(self.st)
            except SystemExit:
                return self.st["partial_verdict"]["why"]
        return None

    def test_a_timed_out_or_startup_failure_attempt_after_an_unattributed_red_attempt_still_refuses(self):
        for concl in ("timed_out", "startup_failure", "cancelled"):
            self.write_obs(5, [{"job": "x-gate", "run_id": 5, "why": "unattributed failure: its signature names no file"}])
            self.run = ("completed", concl, "2")
            why = self.refusal()
            self.assertIsNotNone(why, concl)
            self.assertIn("x-gate", why)

    def test_an_observation_from_another_run_id_never_refuses(self):
        self.write_obs(4, [{"job": "x-gate", "run_id": 4, "why": "unattributed failure: its signature names no file"}])
        self.run = ("completed", "cancelled", "2")      # not red: split_gate stops on it; a red one with no observation refuses
        self.assertIsNone(self.refusal())
        self.run = ("in_progress", "", "1")
        self.assertIsNone(self.refusal())

    def test_an_unattributed_signal_refuses_on_first_sight_and_across_the_rerun_once_path_until_green(self):
        self.run = ("completed", "failure", "1")
        self.assertIn("x-gate", self.refusal() or "")                    # first sight of the red attempt
        self.assertEqual(SL.read_obs("s1")["attempt"], "1")
        self.run = ("completed", "failure", "2")                           # rerun once: still red
        self.assertIn("x-gate", self.refusal() or "")
        self.assertEqual(SL.read_obs("s1")["attempt"], "2")
        self.run, self.rows = ("completed", "success", "3"), GREEN_ROWS    # the green rerun replaces the observation
        self.assertIsNone(self.refusal())
        self.assertEqual(SL.read_obs("s1")["unattributed"], [])

    def test_unreadable_job_rows_on_a_completed_red_run_refuse_with_a_named_reason(self):
        self.rows = None
        why = self.refusal()
        self.assertIsNotNone(why)
        self.assertIn("job rows are unreadable", why)
        self.assertEqual(self.st["partial_verdict"]["verdict"], "refused")

    def test_a_completed_red_run_whose_stored_observation_is_another_runs_refuses_fail_closed(self):
        self.write_obs(4, [])
        self.rows = None
        self.assertIn("run 5", self.refusal() or "")

    def test_a_completed_timed_out_or_startup_failure_run_with_no_observation_refuses(self):
        self.rows = None
        for concl in ("timed_out", "startup_failure"):
            with self.subTest(concl):
                self.run = ("completed", concl, "1")
                self.assertIn("job rows are unreadable", self.refusal() or "")

    def test_a_cancelled_run_with_no_observation_returns_for_split_gate_to_stop_on(self):
        self.rows, self.run = None, ("completed", "cancelled", "1")
        self.assertIsNone(self.refusal())

    def test_dry_run_prints_the_would_refuse_line_stops_like_a_would_be_merge_and_writes_nothing(self):
        before = sorted(p.name for p in self.d.iterdir())
        SL.dry().DRY[0] = True
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as stop:
            SL.refuse_unattributed_signal(self.st)
        self.assertEqual(stop.exception.code, 0)
        self.assertIn("DRY-RUN: would refuse: no observation of run 5: its job rows are unreadable, so unattributed "
                      "signals cannot be ruled out", out.getvalue())
        self.assertIsNone(SL.read_obs("s1"))
        self.assertEqual(sorted(p.name for p in self.d.iterdir()), before)


if __name__ == "__main__":
    unittest.main()
