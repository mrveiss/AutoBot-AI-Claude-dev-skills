"""stack-land satellite gate (#253): a non-required workflow red on the stack tip but green on the base blocks the
land; red on both (or no base run) is a notice; unfinished waits (bounded); a lookup error never passes."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_sat", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_sat", loader))
loader.exec_module(SL)
ST = {"id": "s1", "run_id": 5, "tip": "tipsha", "base": "basesha"}


def row(rid, wf, name, path, status="completed", concl="failure", created=None):
    created = created or SL.datetime.datetime.now(SL.datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return "\t".join([str(rid), wf, name, path, status, concl, f"https://x/runs/{rid}", created])


class Sat(unittest.TestCase):
    def fake(self, tip_rows, base=None, tip_rc=0, base_rc=0):
        """base: {workflow_id: conclusion}; paths are recorded in self.paths."""
        self.paths = []

        def gh(path, *extra):
            self.paths.append(path)
            if "/actions/runs?" in path:
                return tip_rc, "\n".join(tip_rows), ""
            wf = path.split("/workflows/")[1].split("/")[0]
            return base_rc, (base or {}).get(wf, ""), ""
        p = mock.patch.object(SL, "gh_api", gh)
        p.start()
        self.addCleanup(p.stop)

    def run_gate(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            return SL.satellite_problem(ST), err.getvalue()

    def test_red_on_tip_green_on_base_blocks_with_the_run_url(self):
        self.fake([row(9, "11", "SSOT Coverage", ".github/workflows/ssot.yml")], {"11": "success"})
        (gate, why, transient), _ = self.run_gate()
        self.assertEqual((gate, transient), ("satellites", False))
        self.assertEqual(why, "satellite SSOT Coverage red on tip, green on base: https://x/runs/9")
        self.assertIn("workflows/11/runs?head_sha=basesha", self.paths[-1])     # matched by workflow id + base sha

    def test_red_on_both_or_no_base_run_is_a_notice_not_a_block(self):
        for base in ("failure", ""):
            self.fake([row(9, "11", "actionlint", ".github/workflows/a.yml")], {"11": base})
            (gate, _, _), err = self.run_gate()
            self.assertIsNone(gate)
            self.assertIn("notice: satellite actionlint red on tip", err)

    def test_the_tracked_ci_run_and_green_satellites_are_ignored(self):
        self.fake([row(5, "1", "CI", ".github/workflows/ci.yml"), row(6, "2", "CI", ".github/workflows/ci.yml@refs/heads/x"),
                   row(7, "3", "smoke", ".github/workflows/s.yml", concl="success")])
        self.assertEqual(self.run_gate()[0], (None, "", False))

    def test_only_the_latest_run_per_workflow_counts(self):
        self.fake([row(9, "11", "lint", "a.yml", concl="failure"), row(10, "11", "lint", "a.yml", concl="success")],
                  {"11": "success"})
        self.assertEqual(self.run_gate()[0], (None, "", False))

    def test_an_unfinished_satellite_is_transient_pending(self):
        self.fake([row(9, "11", "Co-located Smoke", "a.yml", status="in_progress", concl="")])
        (gate, why, transient), _ = self.run_gate()
        self.assertEqual((gate, transient), ("satellites", True))
        self.assertIn("is in_progress", why)

    def test_the_wait_is_bounded_a_stale_unfinished_satellite_is_a_notice(self):
        old = (SL.datetime.datetime.now(SL.datetime.timezone.utc)
               - SL.datetime.timedelta(seconds=SL.SATELLITE_MAX_AGE_S + 60)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.fake([row(9, "11", "import-hermeticity-sweep", "a.yml", status="queued", concl="", created=old)])
        (gate, _, _), err = self.run_gate()
        self.assertIsNone(gate)
        self.assertIn("not waited on", err)

    def test_lookup_errors_never_pass(self):
        self.fake([], tip_rc=1)
        (gate, _, transient), _ = self.run_gate()
        self.assertEqual((gate, transient), ("satellites", True))
        self.fake([row(9, "11", "actionlint", "a.yml")], base_rc=1)
        (gate, why, transient), _ = self.run_gate()
        self.assertEqual((gate, transient), ("satellites", True))
        self.assertIn("base run unreadable", why)

    def test_member_gates_dies_naming_the_satellite_gate(self):
        st = {**ST, "prs": [], "landed": []}
        with mock.patch.object(SL, "reconcile_merged"), mock.patch.object(SL, "live_main", return_value="basesha"), \
             mock.patch.object(SL, "satellite_problem", return_value=("satellites", "boom", False)):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as e:
                SL.member_gates(st)
        self.assertIn("refused by gate satellites: boom", e.getvalue())


if __name__ == "__main__":
    unittest.main()
