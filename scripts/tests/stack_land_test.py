"""stack-land --land (#96): labels are removed only to freeze syncs and put back on every PR that did not merge; each
refusal names its gate. gh and the pr-coordinator module are faked; nothing touches git or GitHub."""
import contextlib, importlib.machinery, importlib.util, io, unittest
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
        return self.t.rc_for(a)


class Land(unittest.TestCase):
    def setUp(self):
        self.calls, self.findings, self.merge_fail, self.rc_fail = [], (0, "ok", ""), set(), set()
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
        self.real_cleanup = saved["land_cleanup"]
        saved["git"] = SL.git
        SL.land_cleanup = lambda st, warn: None
        self.addCleanup(SL._PC.__setitem__, slice(None), list(SL._PC))   # _PC is a list: restore its content too
        SL._PC[:] = [FakePC(self)]

    def rc_for(self, a):
        """Calls whose joined text contains a marker in rc_fail fail with rc 1."""
        bad = any(m in " ".join(a) for m in self.rc_fail)
        return (1, "", "boom") if bad else (0, "", "")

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
        self.addCleanup(setattr, SL, "die", SL.die)
        SL.die = die
        with self.assertRaises(SystemExit):
            SL.land_preconditions(self.st)
        self.assertTrue(msgs[0].startswith("refused by gate ") or " refused by gate " in msgs[0], msgs[0])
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

    def land_output(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = SL.cmd_land("s1")
        return rc, buf.getvalue()

    def test_report_names_restored_labels(self):
        self.merge_fail = {1}
        rc, out = self.land_output()
        self.assertEqual(rc, 1)
        self.assertIn("refused by gate merge", out)
        self.assertIn("restored on [1, 2, 3]", out)
        self.assertNotIn("could NOT be restored", out)

    def test_restore_failure_is_reported_not_claimed_as_restored(self):
        self.merge_fail = {1}
        self.rc_fail = {"--add-label"}
        rc, out = self.land_output()
        self.assertEqual(rc, 1)
        self.assertIn("could NOT be restored on [1, 2, 3]", out)
        self.assertIn("restored on []", out)

    def test_partial_restore_failure_names_only_the_failed_prs(self):
        self.rc_fail = {"edit 3 "}
        restored, failed = SL.restore_labels(self.st, [1, 2, 3])
        self.assertEqual((restored, failed), ([1, 2], [3]))

    def test_cleanup_failures_are_named_and_fail_the_run(self):
        SL.land_cleanup = self.real_cleanup
        SL.git = lambda *a, **k: (0, "treeX", "") if a[0] != "push" else (1, "", "denied")
        self.st["tip_tree"], self.st["branch"] = "treeX", "stack/s1"
        self.rc_fail = {"unhold ci-slot:1", "conflict-scan"}
        rc, out = self.land_output()
        self.assertEqual(rc, 1)
        for named in ("unhold ci-slot:1", "git push --delete stack/s1", "conflict-scan"):
            self.assertIn(named, out)


class LandOne(unittest.TestCase):
    """land_one: landed is recorded the moment the merge succeeds; live main must be where the last step left it."""
    def setUp(self):
        self.calls, self.main, self.tree = [], "base", "t1"
        saved = {k: getattr(SL, k) for k in ("live_main", "git", "save", "_PC")}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        SL.live_main = lambda: self.main
        SL.save = lambda st: None
        SL.git = lambda *a, **k: (0, self.tree, "")
        self.addCleanup(SL._PC.__setitem__, slice(None), list(SL._PC))
        SL._PC[:] = [type("PC", (), {"sh_rc": lambda _, *a: self.calls.append(a) or (0, "", "")})()]
        self.st = {"base": "base", "landed": []}
        self.step = {"pr": 5, "head": "h5", "tree": "t1"}

    def test_landed_before_the_tree_check_so_a_failure_never_relabels_a_merged_pr(self):
        self.tree = "other"
        why = SL.land_one(self.st, self.step)
        self.assertIn("merged, then refused by gate tree-check", why)
        self.assertEqual(self.st["landed"], [5])

    def test_landed_before_a_failing_fetch(self):
        def boom(*a, **k):
            raise SystemExit("fetch failed")
        SL.git = boom
        with self.assertRaises(SystemExit):
            SL.land_one(self.st, self.step)
        self.assertEqual(self.st["landed"], [5])

    def test_main_moved_before_the_merge_stops_without_merging(self):
        self.main = "someone-else"
        why = SL.land_one(self.st, self.step)
        self.assertIn("gate main-moved", why)
        self.assertEqual((self.st["landed"], self.calls), ([], []))

    def test_next_merge_expects_the_commit_the_previous_one_produced(self):
        reads = iter(["base", "m1", "other-landed-meanwhile"])      # before merge 5, after merge 5, before merge 6
        SL.live_main = lambda: next(reads)
        self.assertIsNone(SL.land_one(self.st, self.step))
        self.assertEqual(self.st["expected_main"], "m1")
        self.assertIn("gate main-moved", SL.land_one(self.st, {"pr": 6, "head": "h6", "tree": "t1"}))
        self.assertEqual(self.st["landed"], [5])


if __name__ == "__main__":
    unittest.main()
