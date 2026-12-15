"""stack-land: a stack whose members are all already MERGED (or landed) is not in flight and is retired; a stack older
than STACK_LAND_INFLIGHT_MAX_AGE_HOURS never counts and needs no GitHub lookup. Pure: network stubbed."""
import _sandbox  # noqa: F401
import datetime, importlib.machinery, importlib.util, io, json, unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("sl_inflight", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_inflight", ld))
ld.exec_module(SL)

GREEN = ("completed", "success", "", "")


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

    def test_old_stack_is_ignored_with_one_warning_and_no_lookup(self):
        old = stack(hours=48)
        err = io.StringIO()
        with mock.patch.object(SL, "pr_merged") as pm, mock.patch.object(SL, "run_info") as ri, redirect_stderr(err):
            self.assertFalse(SL.stack_in_flight(old))
            self.assertFalse(SL.stack_in_flight(old))
        pm.assert_not_called()
        ri.assert_not_called()
        self.assertEqual(err.getvalue().count("not counted as in flight"), 1)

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
                mock.patch.object(SL, "run_info", return_value=GREEN), \
                mock.patch.object(SL, "stack_tips", return_value={}), \
                mock.patch.object(
                    SL, "retire_stack", side_effect=lambda st, t, r: retired.append((st["id"], r)) or []), \
                redirect_stderr(io.StringIO()):
            out = SL.inflight_stacks()
        self.assertEqual([s["id"] for s in out], ["live"])
        self.assertEqual(retired, [("drained", "every member already merged")])
        self.assertNotIn(0, looked)
        self.assertEqual(sorted(looked), [1, 2, 7])      # only the two young stacks were looked up


if __name__ == "__main__":
    unittest.main()
