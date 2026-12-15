"""stack-land: a stack whose members are all already MERGED (or landed) is not in flight and is retired; a stack older
than STACK_LAND_INFLIGHT_MAX_AGE_HOURS never counts and needs no GitHub lookup. Pure: network stubbed."""
import _sandbox  # noqa: F401
import datetime, importlib.machinery, importlib.util, io, json, subprocess, tempfile, unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("sl_inflight", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_inflight", ld))
ld.exec_module(SL)

TIP = "t" * 40
GREEN = ("completed", "success", TIP, "")
RED = ("completed", "failure", "", "")


def stack(sid="s1", prs=(1, 2), hours=1.0, **kw):
    created = (datetime.datetime.now() - datetime.timedelta(hours=hours)).isoformat()
    return {"id": sid, "run_id": 5, "created": created, "landed": [], "prs": [{"pr": n} for n in prs], **kw}


class InFlight(unittest.TestCase):
    def setUp(self):
        SL.DRAINED.clear()
        SL._AGED_WARNED.clear()

    def test_green_stack_with_unmerged_member_is_in_flight(self):
        with mock.patch.object(SL, "pr_merged", side_effect=lambda n: n == 1), \
                mock.patch.object(SL, "run_info", return_value=GREEN):
            self.assertTrue(SL.stack_in_flight(stack()))
        self.assertEqual(SL.DRAINED, [])

    def test_all_members_merged_is_not_in_flight_and_is_queued_for_retire(self):
        with mock.patch.object(SL, "pr_merged", return_value=True), \
                mock.patch.object(SL, "run_info", return_value=GREEN):
            self.assertFalse(SL.stack_in_flight(stack()))
        self.assertEqual(SL.DRAINED, ["s1"])

    def test_merged_lookup_failure_fails_closed(self):
        with mock.patch.object(SL.pc(), "sh_rc", return_value=(1, "", "boom")):
            self.assertFalse(SL.pr_merged(1))
        with mock.patch.object(SL.pc(), "sh_rc", return_value=(0, "MERGED\n", "")):
            self.assertTrue(SL.pr_merged(1))

    def test_old_red_stack_is_ignored_with_one_warning_and_no_pr_lookup(self):
        old = stack(hours=48)
        err = io.StringIO()
        with mock.patch.object(SL, "pr_merged") as pm, \
                mock.patch.object(SL, "run_info", return_value=("completed", "failure", "", "")), redirect_stderr(err):
            self.assertFalse(SL.stack_in_flight(old))
            self.assertFalse(SL.stack_in_flight(old))
        pm.assert_not_called()
        self.assertEqual(err.getvalue().count("not counted as in flight"), 1)

    def test_old_running_or_green_unlanded_stack_is_never_aged_out(self):
        old = stack(hours=72)
        with mock.patch.object(SL, "pr_merged", return_value=False):
            for ri in (("in_progress", "", "", ""), ("queued", "", "", ""), GREEN):
                with mock.patch.object(SL, "run_info", return_value=ri):
                    self.assertTrue(SL.stack_in_flight(old), ri)

    def test_pr_merged_timeout_or_oserror_fails_closed(self):
        for exc in (subprocess.TimeoutExpired(["gh"], 1), OSError("no gh")):
            with mock.patch.object(SL.pc(), "sh_rc", side_effect=exc):
                self.assertFalse(SL.pr_merged(1))

    def test_max_age_is_env_backed_default_24(self):
        self.assertEqual(SL.INFLIGHT_MAX_AGE_HOURS, 24.0)


class ScanRetires(unittest.TestCase):
    def test_scan_skips_old_files_without_network_and_retires_drained(self):
        tmp = __import__("tempfile").TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        for st in (stack("old", hours=100), stack("drained", hours=2), stack("live", prs=(7,), hours=2)):
            (d / f"{st['id']}.json").write_text(json.dumps(st), encoding="utf-8")
        looked = []
        retired = []
        with mock.patch.object(SL, "STATE", d), \
                mock.patch.object(SL, "pr_merged", side_effect=lambda n: looked.append(n) or n != 7), \
                mock.patch.object(SL, "run_info", side_effect=lambda st: RED if st["id"] == "old" else GREEN), \
                mock.patch.object(SL, "stack_tips", return_value={}), \
                mock.patch.object(
                    SL, "retire_stack", side_effect=lambda st, t, r: retired.append((st["id"], r)) or []), \
                redirect_stderr(io.StringIO()):
            out = SL.inflight_stacks()
        self.assertEqual([s["id"] for s in out], ["live"])
        self.assertEqual(retired, [("drained", "every member already merged")])
        self.assertNotIn(0, looked)
        self.assertEqual(sorted(set(looked)), [1, 2, 7])      # an old red stack costs no PR lookups


class RetireDrained(unittest.TestCase):
    def setUp(self):
        SL.DRAINED.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def write(self, **kw):
        st = stack("d1", prs=(1,), hours=2, branch="stack/d1", tip="t" * 40, **kw)
        (self.d / "d1.json").write_text(json.dumps(st), encoding="utf-8")

    def run_scan(self, locked, exclude=()):
        lock_calls = []
        real_try = SL.try_lock

        def try_lock():
            f = real_try()
            lock_calls.append(f is not None)
            return f
        SL._LOCK_HELD[:] = [1] if locked else []
        self.addCleanup(SL._LOCK_HELD.clear)
        with mock.patch.object(SL, "STATE", self.d), mock.patch.object(SL, "pr_merged", return_value=True), \
                mock.patch.object(SL, "run_info", return_value=GREEN), mock.patch.object(SL, "try_lock", try_lock), \
                mock.patch.object(SL, "git", return_value=(0, "", "")), mock.patch.object(SL, "gh_api",
                                                                                          return_value=(1, "", "")), \
                redirect_stderr(io.StringIO()):
            return SL.inflight_stacks(exclude), lock_calls

    def test_real_retire_chain_unlocked_takes_and_releases_the_lock(self):
        self.write()
        out, calls = self.run_scan(locked=False)
        self.assertEqual(out, [])
        self.assertEqual(calls, [True])
        self.assertTrue(json.loads((self.d / "d1.json").read_text(encoding="utf-8"))["retired"]["done"])
        with mock.patch.object(SL, "STATE", self.d):
            lock = SL.try_lock()
        self.assertIsNotNone(lock)       # released again
        lock.close()

    def test_real_retire_chain_with_lock_held_retires_inline(self):
        self.write()
        out, calls = self.run_scan(locked=True)
        self.assertEqual((out, calls), ([], []))
        self.assertTrue(json.loads((self.d / "d1.json").read_text(encoding="utf-8"))["retired"]["done"])

    def test_the_stack_being_landed_is_excluded(self):
        self.write()
        out, _ = self.run_scan(locked=True, exclude=("d1",))
        self.assertEqual(out, [])
        self.assertNotIn("retired", json.loads((self.d / "d1.json").read_text(encoding="utf-8")))

    def test_last_member_merging_mid_loop_does_not_retire_the_landing_stack(self):
        self.write()
        SL._LOCK_HELD[:] = [1]
        self.addCleanup(SL._LOCK_HELD.clear)
        with mock.patch.object(SL, "STATE", self.d), mock.patch.object(SL, "pr_merged", return_value=True), \
                mock.patch.object(SL, "run_info", return_value=GREEN), \
                mock.patch.object(SL, "retire_stack") as rs:
            SL.inflight_stacks(("d1",))        # what the land loop's overlap scan passes for its own stack
        rs.assert_not_called()

    def test_recheck_under_the_lock_keeps_a_stack_with_a_member_left(self):
        self.write()
        SL.DRAINED.append("d1")
        with mock.patch.object(SL, "STATE", self.d), mock.patch.object(SL, "pr_merged", return_value=False), \
                mock.patch.object(SL, "retire_stack") as rs:
            SL._LOCK_HELD[:] = [1]
            self.addCleanup(SL._LOCK_HELD.clear)
            SL.retire_drained()
        rs.assert_not_called()


class MainGreenViaLandedStack(unittest.TestCase):
    BASE = "a" * 40

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)

    def put(self, **kw):
        st = {**stack("L1", prs=(1, 2)), "landed": [1, 2], "expected_main": self.BASE, "tip": TIP, **kw}
        (self.d / "L1.json").write_text(json.dumps(st), encoding="utf-8")

    def why(self, run=GREEN, direct="no completed ci.yml run at base aaaaaaaaa"):
        with mock.patch.object(SL, "STATE", self.d), mock.patch.object(SL, "run_info", return_value=run), \
                mock.patch.object(SL, "direct_main_ci_why", return_value=direct) as dm:
            return SL.main_ci_why(self.BASE), dm

    def test_landed_green_stack_that_produced_the_base_proves_main_green(self):
        self.put()
        why, dm = self.why()
        self.assertEqual(why, "")
        dm.assert_not_called()

    def test_no_such_stack_falls_back_to_the_direct_run_and_keeps_the_refusal(self):
        self.put(expected_main="b" * 40)
        why, dm = self.why()
        self.assertEqual(why, "no completed ci.yml run at base aaaaaaaaa")
        dm.assert_called_once()

    def test_direct_green_run_still_accepted_without_a_stack(self):
        why, _ = self.why(direct="")
        self.assertEqual(why, "")

    def test_green_run_of_a_different_head_is_not_evidence(self):
        self.put()
        self.assertNotEqual(self.why(run=("completed", "success", "f" * 40, ""))[0], "")

    def test_red_or_partly_landed_stack_is_not_evidence(self):
        self.put()
        self.assertNotEqual(self.why(run=("completed", "failure", "", ""))[0], "")
        self.put(landed=[1])
        self.assertNotEqual(self.why()[0], "")

    def test_split_gate_uses_the_same_check(self):
        self.put()
        st = {**stack("R1"), "base": self.BASE, "rerun": True}
        with mock.patch.object(SL, "STATE", self.d), mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "run_info", return_value=("completed", "failure", "", "")), \
                mock.patch.object(SL, "direct_main_ci_why", return_value="no completed ci.yml run at base x"):
            # the landed stack's run is looked up with the same (stubbed) run_info, which is red here: refused
            with self.assertRaises(SystemExit):
                SL.split_gate(st)
        with mock.patch.object(SL, "STATE", self.d), mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "run_info", side_effect=lambda s: GREEN if s["id"] == "L1" else RED), \
                mock.patch.object(SL, "direct_main_ci_why", return_value="no completed ci.yml run at base x"):
            self.assertIsNone(SL.split_gate(st))
        self.assertTrue(st["main_ok"])


if __name__ == "__main__":
    unittest.main()
