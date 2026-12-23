"""The ci-dispatch-watchdog status is a parking artifact, not a CI verdict: ledger never records it as red/green,
and the set is declared once (pr_state.PARKING_ARTIFACTS) and shared with pr-coordinator."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path

from ledger_carry_test import LG, B, FakeR, Base, rows

PC_PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")


def pr_record(state):
    return {"number": 7, "title": "t", "headRefOid": B,
            "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": state}}}]}}


class ParkingArtifact(Base):
    def run_update(self, state, value):
        self.addCleanup(setattr, LG, "_rollup", LG._rollup)
        LG._rollup = lambda n, head=None: value
        r = FakeR()
        r.h["lg:pr:7"] = {}
        LG.update_pr(r, pr_record(state))
        return r.hgetall("lg:pr:7")

    def test_watchdog_only_red_is_none(self):
        d = self.run_update("FAILURE", rows(ci_dispatch_watchdog="FAILURE"))
        self.assertEqual((d["ci"], d["fails"]), ("none", ""))

    def test_watchdog_only_success_is_none(self):
        d = self.run_update("SUCCESS", rows(ci_dispatch_watchdog="SUCCESS"))
        self.assertEqual((d["ci"], d["fails"]), ("none", ""))

    def test_watchdog_plus_real_failure_is_red_listing_only_the_real_one(self):
        d = self.run_update("FAILURE", rows(ci_dispatch_watchdog="FAILURE", smoke_test="FAILURE"))
        self.assertEqual((d["ci"], d["fails"]), ("red", "smoke-test"))

    def test_failing_never_lists_the_artifact(self):
        self.addCleanup(setattr, LG, "_rollup", LG._rollup)
        LG._rollup = lambda n, head=None: rows(ci_dispatch_watchdog="FAILURE")
        self.assertEqual(LG.failing("7"), "")

    def test_a_stack_ci_status_is_never_a_verdict(self):
        """#348: stack-land's per-PR status is informational, whatever state the rollup takes from it."""
        for state, value, want in (("FAILURE", rows(stack_ci="FAILURE", smoke_test="SUCCESS"), "incomplete"),
                                   ("PENDING", rows(stack_ci="PENDING", ci_dispatch_watchdog="SUCCESS"), "none"),
                                   ("FAILURE", rows(stack_ci="FAILURE"), "none"),
                                   ("FAILURE", rows(stack_ci="FAILURE", smoke_test="FAILURE"), "red"),
                                   ("PENDING", rows(stack_ci="SUCCESS", smoke_test="PENDING"), "running")):
            self.assertEqual(self.run_update(state, value)["ci"], want, value)

    def test_one_declaration_shared_with_pr_coordinator(self):
        loader = importlib.machinery.SourceFileLoader("pc_parking", PC_PATH)
        pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc_parking", loader))
        loader.exec_module(pc)
        self.assertEqual(pc.PARKING_ARTIFACTS, LG.parking_artifacts())
        self.assertIn("ci-dispatch-watchdog", LG.parking_artifacts())


if __name__ == "__main__":
    unittest.main()
