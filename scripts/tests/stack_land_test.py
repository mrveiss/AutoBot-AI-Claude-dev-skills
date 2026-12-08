"""stack-land --land (#96): labels are removed only to freeze syncs and put back on every PR that did not merge; each
refusal names its gate. gh and the pr-coordinator module are faked; nothing touches git or GitHub."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_t", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_t", loader))
loader.exec_module(SL)


class FakePC:
    def __init__(self, test): self.t = test
    def sh_rc(self, *a):
        self.t.calls.append(a)
        if "--findings-gate" in a:
            return self.t.findings
        return (0, "", "")


class Land(unittest.TestCase):
    def setUp(self):
        self.calls, self.findings, self.merge_fail = [], (0, "ok", ""), set()
        self.st = {"id": "s1", "prs": [{"pr": n, "head": f"h{n}", "tree": "t"} for n in (1, 2, 3)], "landed": []}
        saved = {k: getattr(SL, k) for k in ("load", "ensure_scratch", "run_info", "live_main", "pr_facts", "check_pr",
                                              "land_one", "land_cleanup", "_PC")}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        SL.load, SL.ensure_scratch, SL.live_main = lambda sid: self.st, lambda: None, lambda: "base"
        SL.run_info = lambda st: ("completed", "success", "tip", "")
        self.st.update(tip="tip", base="base")
        SL.pr_facts = lambda n: {"headRefOid": f"h{n}", "labels": [{"name": "land-next"}]}
        SL.check_pr = lambda n, f=None: []
        SL.land_one = self.land_one
        SL.land_cleanup = lambda st: None
        SL._PC[:] = [FakePC(self)]

    def land_one(self, st, s):
        if s["pr"] in self.merge_fail:
            return f"#{s['pr']} refused by gate merge (gh pr merge): boom"
        st["landed"].append(s["pr"])

    def edits(self, flag):
        return [int(a[3]) for a in self.calls if a[:3] == ("gh", "pr", "edit") and flag in a]

    def test_all_merged_no_label_restored(self):
        self.assertEqual(SL.cmd_land("s1"), 0)
        self.assertEqual(self.edits("--remove-label"), [1, 2, 3])
        self.assertEqual(self.edits("--add-label"), [])

    def test_merge_refusal_restores_label_on_unmerged_only(self):
        self.merge_fail = {2}
        self.assertEqual(SL.cmd_land("s1"), 1)
        self.assertEqual(self.st["landed"], [1])
        self.assertEqual(self.edits("--add-label"), [2, 3])

    def test_precondition_refusal_never_touches_labels_and_names_the_gate(self):
        self.findings = (1, "findings failed", "")
        with self.assertRaises(SystemExit):
            SL.cmd_land("s1")
        self.assertEqual(self.edits("--remove-label") + self.edits("--add-label"), [])

    def refusal(self):
        msgs = []

        def die(m, rc=1):
            msgs.append(m)
            raise SystemExit(rc)
        SL.die = die
        self.addCleanup(setattr, SL, "die", SL.die.__class__ and DIE)
        with self.assertRaises(SystemExit):
            SL.land_preconditions(self.st)
        return msgs[0]

    def test_each_precondition_refusal_names_its_gate(self):
        self.findings = (1, "x", "")
        self.assertIn("gate findings-gate: #1", self.refusal())
        self.findings = (0, "ok", "")
        SL.check_pr = lambda n, f=None: ["no ledger approve at head"]
        self.assertIn("gate pr-checks: #1: no ledger approve", self.refusal())
        SL.check_pr, SL.live_main = (lambda n, f=None: []), (lambda: "moved")
        self.assertIn("gate main-moved", self.refusal())
        SL.run_info = lambda st: ("in_progress", "", "tip", "")
        self.assertIn("gate stack-run", self.refusal())

    def test_report_names_restored_labels(self):
        self.merge_fail = {1}
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            SL.cmd_land("s1")
        self.assertIn("refused by gate merge", buf.getvalue())
        self.assertIn("restored on [1, 2, 3]", buf.getvalue())


DIE = SL.die

if __name__ == "__main__":
    unittest.main()
