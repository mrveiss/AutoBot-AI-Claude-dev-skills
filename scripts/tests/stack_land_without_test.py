"""stack-land --land ID --without N[,M] (#221): a GREEN stack lands without the members that fail a per-member land
gate right now; a member that passes every gate is not ejectable; stack-level gates are unchanged; a plain --land
refusal on a per-member gate prints the exact --without command. gh, pr-coordinator and git are faked."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_wo", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_wo", loader))
loader.exec_module(SL)
NAMES = ("load", "ensure_scratch", "run_info", "live_main", "pr_facts", "check_pr", "land_one", "save",
         "mark_untested", "retire_stack", "stack_tips", "inflight_clash", "untested_since", "cmd_split",
         "reconcile_merged", "land_cleanup")


class FakePC:
    def __init__(self, test): self.t = test
    def step_deadline(self, secs): return contextlib.nullcontext()
    def sh_rc(self, *a, **kw):
        self.t.calls.append(a)
        return self.t.findings.get(a[-1], (0, "ok", "")) if "--findings-gate" in a else (0, "", "")


class Without(unittest.TestCase):
    def setUp(self):
        self.calls, self.findings, self.heads, self.checks, self.marked, self.retired = [], {}, {}, {}, [], []
        self.st = {"id": "s1", "prs": [{"pr": n, "head": f"h{n}"} for n in (1, 2, 3, 4)], "landed": [],
                   "tip": "tip", "base": "base"}
        saved = {k: getattr(SL, k) for k in NAMES}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        self.addCleanup(SL._PC.__setitem__, slice(None), list(SL._PC))
        SL._PC[:] = [FakePC(self)]
        SL.load, SL.ensure_scratch, SL.live_main = lambda sid: self.st, lambda: None, lambda: "base"
        SL.run_info = lambda st: self.run
        self.run = ("completed", "success", "tip", "")
        SL.pr_facts = lambda n: {"headRefOid": self.heads.get(n, f"h{n}"), "labels": [{"name": SL.SLOT_LABEL}]}
        SL.check_pr = lambda n, f=None, metadata=False: self.checks.get(n, [])
        SL.land_one = self.land_one
        SL.save, SL.mark_untested = lambda st: None, self.marked.append
        SL.retire_stack = lambda st, tips, why: self.retired.append(why) or []
        SL.stack_tips, SL.inflight_clash = lambda st: [], lambda st, landable: {}
        SL.untested_since, SL.reconcile_merged = lambda: "", lambda st: None
        SL.cmd_split = lambda sid: "split"

    def land_one(self, st, s, tree_check=True):
        self.tree_check = tree_check
        st["landed"].append(s["pr"])

    def run_cmd(self, fn, *a):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = fn(*a)
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def edits(self, flag):
        return [int(a[3]) for a in self.calls if a[:3] == ("gh", "pr", "edit") and flag in a]

    def test_the_rest_land_in_order_main_is_marked_untested_and_the_reason_is_printed(self):
        self.heads[3] = "moved"                                          # head-moved after the build
        rc, out, _ = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertEqual((rc, self.st["landed"]), (0, [1, 2, 4]))
        self.assertEqual((self.marked, self.retired, self.tree_check), (["s1"], ["land without"], False))
        self.assertIn("LANDED: [1, 2, 4]  NOT landed: [3]", out)
        self.assertIn("EJECTED #3 (not landed): head-moved: #3 head moved h3 -> moved", out)
        self.assertEqual(self.st["partial_landed"]["culprits"], [3])
        self.assertEqual(self.edits("--remove-label"), [1, 2, 4])

    def test_each_per_member_gate_makes_a_member_ejectable(self):
        self.checks[2] = ["21 unresolved threads"]
        self.findings["3"] = (1, "findings failed", "")
        rc, out, _ = self.run_cmd(SL.cmd_land_without, "s1", [2, 3])
        self.assertEqual((rc, self.st["landed"]), (0, [1, 4]))
        self.assertIn("EJECTED #2 (not landed): pr-checks: #2: 21 unresolved threads", out)
        self.assertIn("EJECTED #3 (not landed): findings-gate: #3: findings failed", out)

    def test_a_member_that_passes_every_gate_is_not_ejectable(self):
        rc, _, err = self.run_cmd(SL.cmd_land_without, "s1", [2])
        self.assertEqual(rc, 1)
        self.assertIn("#2 passes every land gate", err)
        self.assertEqual((self.st["landed"], self.marked, self.edits("--remove-label")), ([], [], []))

    def test_one_eligible_name_among_ineligible_refuses_the_whole_land(self):
        self.heads[3] = "moved"
        rc, _, err = self.run_cmd(SL.cmd_land_without, "s1", [3, 2])
        self.assertEqual((rc, self.st["landed"]), (1, []))
        self.assertIn("#2 passes every land gate", err)

    def test_a_remaining_member_failing_a_gate_refuses_and_names_it(self):
        self.heads[3] = "moved"
        self.checks[4] = ["no ledger approve at head"]
        rc, _, err = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertEqual((rc, self.st["landed"]), (1, []))
        self.assertIn("refused by gate pr-checks: #4: no ledger approve", err)

    def test_unknown_landed_or_all_members_are_refused(self):
        self.st["landed"] = [1]
        for names, why in (([9], "not an unlanded member"), ([1], "not an unlanded member"),
                           ([2, 3, 4], "nothing to land")):
            rc, _, err = self.run_cmd(SL.cmd_land_without, "s1", names)
            self.assertEqual(rc, 1)
            self.assertIn(why, err)

    def test_stack_level_gates_are_unchanged(self):
        self.heads[3] = "moved"
        self.run = ("in_progress", "", "tip", "")
        self.assertIn("refused by gate stack-run", self.run_cmd(SL.cmd_land_without, "s1", [3])[2])
        self.run = ("completed", "success", "tip", "")
        SL.live_main = lambda: "moved-main"
        self.assertIn("refused by gate main-moved", self.run_cmd(SL.cmd_land_without, "s1", [3])[2])
        SL.live_main = lambda: ""
        self.assertIn("refused by gate main-tip-unreadable", self.run_cmd(SL.cmd_land_without, "s1", [3])[2])
        self.run = ("completed", "failure", "tip", "")
        self.assertEqual(self.run_cmd(SL.cmd_land_without, "s1", [3])[0], "split")      # red: bisects, as --land
        self.assertEqual(self.st["landed"], [])

    def test_an_untested_main_refuses_a_second_untested_land(self):
        SL.untested_since = lambda: "s0"
        rc, _, err = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertEqual(rc, 1)
        self.assertIn("untested", err)

    def test_a_plain_land_refusal_prints_the_exact_without_command(self):
        self.heads[3] = "moved"
        self.checks[4] = ["threads"]
        rc, _, err = self.run_cmd(SL.cmd_land, "s1")
        self.assertEqual(rc, 1)
        self.assertIn("refused by gate head-moved: #3", err)
        self.assertIn("stack-land --land s1 --without 3,4", err)
        self.assertEqual(self.edits("--remove-label"), [])

    def test_a_partial_land_refusal_prints_no_hint(self):
        self.heads[3] = "moved"
        _, _, err = self.run_cmd(SL.member_gates, self.st, {1, 3}, False)
        self.assertNotIn("--without", err)


class Cli(unittest.TestCase):
    def test_parse_without(self):
        self.assertEqual(SL.parse_without("3,#4"), [3, 4])
        for bad in ("", "x", "3,y"):
            with self.assertRaises(SystemExit):
                with contextlib.redirect_stderr(io.StringIO()):
                    SL.parse_without(bad)

    def test_the_flag_needs_land_and_excludes_partial(self):
        ap = SL.build_parser()
        for argv in (["--status", "s1", "--without", "3"], ["--land", "s1", "--partial", "--without", "3"]):
            with mock.patch.object(SL, "try_lock", return_value=None), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    SL.dispatch(ap, ap.parse_args(argv))

    def test_land_without_dispatches(self):
        ap = SL.build_parser()
        with mock.patch.object(SL, "try_lock", return_value=object()), \
                mock.patch.object(SL, "cmd_land_without", return_value=0) as c:
            self.assertEqual(SL.dispatch(ap, ap.parse_args(["--land", "s1", "--without", "3,4"])), 0)
        c.assert_called_once_with("s1", [3, 4])


if __name__ == "__main__":
    unittest.main()
