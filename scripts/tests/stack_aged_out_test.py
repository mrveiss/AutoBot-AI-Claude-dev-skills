"""stack-land: a stack past INFLIGHT_MAX_AGE_HOURS whose run concluded red is recorded once (`aged_out`) and never has
its run read again; an unconcluded aged run and a fresh red stack behave as before. Pure: network stubbed."""
import _sandbox  # noqa: F401
import datetime, tempfile, importlib.machinery, importlib.util, json, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("sl_aged_out", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_aged_out", ld))
ld.exec_module(SL)

RED = ["completed", "failure", "", ""]
RUNNING = ["in_progress", "", "", ""]


def stack(sid, hours, **kw):
    created = (datetime.datetime.now() - datetime.timedelta(hours=hours)).isoformat()
    st = {"id": sid, "run_id": 5, "created": created, "landed": [], "prs": [{"pr": 1}], **kw}
    (SL.STATE / f"{sid}.json").write_text(json.dumps(st), encoding="utf-8")
    return st


def reread(sid):
    return json.loads((SL.STATE / f"{sid}.json").read_text(encoding="utf-8"))


class AgedOut(unittest.TestCase):
    def setUp(self):
        SL.DRAINED.clear()
        SL._AGED_WARNED.clear()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(SL, "STATE", Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def test_aged_red_stack_makes_no_run_read_on_the_second_pass(self):
        stack("aged-red", 48)
        with mock.patch.object(SL, "run_info", return_value=RED) as ri, mock.patch.object(SL, "pr_merged") as pm:
            self.assertEqual(SL.inflight_stacks(), [])
            self.assertEqual(ri.call_count, 1)
            self.assertEqual(reread("aged-red")["aged_out"]["conclusion"], "failure")
            self.assertEqual(SL.inflight_stacks(), [])
            self.assertEqual(ri.call_count, 1)        # second pass: no read
        pm.assert_not_called()

    def test_aged_unconcluded_stack_is_read_every_pass_and_in_flight(self):
        stack("aged-run", 72)
        with mock.patch.object(SL, "run_info", return_value=RUNNING) as ri, \
                mock.patch.object(SL, "pr_merged", return_value=False):
            self.assertEqual([s["id"] for s in SL.inflight_stacks()], ["aged-run"])
            self.assertEqual([s["id"] for s in SL.inflight_stacks()], ["aged-run"])
        self.assertEqual(ri.call_count, 2)
        self.assertNotIn("aged_out", reread("aged-run"))

    def test_fresh_red_stack_is_unchanged_and_not_recorded(self):
        stack("fresh-red", 1)
        with mock.patch.object(SL, "run_info", return_value=RED) as ri:
            self.assertEqual(SL.inflight_stacks(), [])
            self.assertEqual(SL.inflight_stacks(), [])
        self.assertEqual(ri.call_count, 2)
        self.assertNotIn("aged_out", reread("fresh-red"))

    def test_rerun_aged_stack_is_still_read(self):
        stack("aged-rerun", 48, rerun=True)
        with mock.patch.object(SL, "run_info", return_value=RED) as ri:
            SL.inflight_stacks()
            SL.inflight_stacks()
        self.assertEqual(ri.call_count, 2)
        self.assertNotIn("aged_out", reread("aged-rerun"))


if __name__ == "__main__":
    unittest.main()
