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
         "reconcile_merged", "land_cleanup", "clear_untested", "member_files")


class FakePC:
    def __init__(self, test): self.t = test
    def step_deadline(self, secs): return contextlib.nullcontext()
    def sh_rc(self, *a, **kw):
        self.t.calls.append(a)
        if a[:3] == ("gh", "pr", "comment") and self.t.comment_rc:
            return self.t.comment_rc, "", "boom"
        return self.t.findings.get(a[-1], (0, "ok", "")) if "--findings-gate" in a else (0, "", "")


THREADS = "21 unresolved review thread(s) (answer every CodeRabbit before CI)"


class Without(unittest.TestCase):
    def setUp(self):
        self.calls, self.findings, self.heads, self.checks, self.marked, self.retired = [], {}, {}, {}, [], []
        self.comment_rc, self.cleared, self.files, self.mergeable = 0, [], {}, "MERGEABLE"
        self.st = {"id": "s1", "prs": [{"pr": n, "head": f"h{n}"} for n in (1, 2, 3, 4)], "landed": [],
                   "tip": "tip", "base": "base"}
        saved = {k: getattr(SL, k) for k in NAMES}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        self.addCleanup(SL._PC.__setitem__, slice(None), list(SL._PC))
        SL._PC[:] = [FakePC(self)]
        SL.load, SL.ensure_scratch, SL.live_main = lambda sid: self.st, lambda: None, lambda: "base"
        SL.run_info = lambda st: self.run
        self.run = ("completed", "success", "tip", "")
        SL.pr_facts = lambda n: {"headRefOid": self.heads.get(n, f"h{n}"), "labels": [{"name": SL.SLOT_LABEL}],
                                    "mergeable": self.mergeable}
        SL.check_pr = lambda n, f=None, metadata=False: self.checks.get(n, [])
        SL.land_one = self.land_one
        SL.save, SL.mark_untested = lambda st: None, self.marked.append
        SL.retire_stack = lambda st, tips, why: self.retired.append(why) or []
        SL.stack_tips, SL.inflight_clash = lambda st: [], lambda st, landable: {}
        SL.untested_since, SL.reconcile_merged = lambda: "", lambda st: self.calls.append(("reconcile",))
        SL.clear_untested = lambda st: self.cleared.append(st["id"])
        SL.member_files = lambda st: self.files
        SL.cmd_split = lambda sid: "split"

    def land_one(self, st, s, tree_check=True):
        self.tree_check = tree_check
        st["landed"].append(s["pr"])
        SL.mark_landing_untested(st)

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
        self.checks[2] = [THREADS]
        self.findings["3"] = (1, "#3 findings gate: failure", "")
        rc, out, _ = self.run_cmd(SL.cmd_land_without, "s1", [2, 3])
        self.assertEqual((rc, self.st["landed"]), (0, [1, 4]))
        self.assertIn("EJECTED #2 (not landed): pr-checks: #2: " + THREADS, out)
        self.assertIn("EJECTED #3 (not landed): findings-gate: #3: #3 findings gate: failure", out)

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

    def test_another_stacks_untested_mark_refuses_the_verifying_stacks_is_cleared(self):
        self.heads[3] = "moved"
        SL.untested_since = lambda: "s0"
        rc, _, err = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertEqual((rc, self.cleared), (1, []))
        self.assertIn("untested", err)
        self.st["verifies_partial"] = "s0"                     # s1 is the stack built to verify s0's partial land
        rc, _, _ = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertEqual((rc, self.cleared, self.st["landed"]), (0, ["s1"], [1, 2, 4]))
        self.assertEqual(self.marked, ["s1"])                  # and the new landing marks main untested again

    def test_a_member_sharing_a_file_with_an_ejected_one_is_co_ejected_with_the_files(self):
        self.heads[3] = "moved"
        self.files = {1: {"a.py"}, 2: {"shared.py", "z.py"}, 3: {"shared.py", "z.py", "c.py"}, 4: {"d.py"}}
        rc, out, _ = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertEqual((rc, self.st["landed"]), (0, [1, 4]))
        self.assertIn("EJECTED #2 (not landed): overlap: shares changed file(s) with ejected #3: shared.py, z.py", out)
        self.assertIn("EJECTED #3 (not landed): head-moved", out)
        self.assertEqual(self.st["partial_landed"]["culprits"], [2, 3])

    def test_everything_overlapping_leaves_nothing_to_land(self):
        self.heads[3] = "moved"
        self.files = {n: {"shared.py"} for n in (1, 2, 3, 4)}
        rc, _, err = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertEqual((rc, self.st["landed"]), (1, []))
        self.assertIn("nothing to land", err)

    def test_a_findings_tool_error_or_unknown_mergeability_is_not_ejectable(self):
        self.findings["3"] = (1, "#3 findings gate: run not started within 600s", "")
        rc, _, err = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertEqual(rc, 1)
        self.assertIn("not a gate verdict", err)
        self.findings["3"] = (2, "crash", "")
        self.assertIn("not a gate verdict", self.run_cmd(SL.cmd_land_without, "s1", [3])[2])
        self.findings.clear()
        self.mergeable, self.checks[3] = "UNKNOWN", ["mergeable=UNKNOWN"]
        self.assertIn("not a gate verdict", self.run_cmd(SL.cmd_land_without, "s1", [3])[2])
        self.assertEqual(self.st["landed"], [])

    def test_a_pending_findings_gate_rc4_is_a_transient_refusal_never_an_eject(self):
        """#240: rc 4 (run still in flight at the call budget) blocks the land but never ejects the member."""
        self.findings["3"] = (4, "#3 findings gate: pending after 90s (run 9 queued)", "")
        rc, _, err = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertEqual(rc, 1)
        self.assertIn("not a gate verdict", err)
        self.assertEqual(self.st["landed"], [])

    def test_only_a_failure_conclusion_is_a_findings_verdict(self):
        for concl in ("cancelled", "startup_failure", "timed_out", "skipped", "stale", ""):
            self.findings["3"] = (1, f"#3 findings gate: {concl}", "")
            self.assertIn("not a gate verdict", self.run_cmd(SL.cmd_land_without, "s1", [3])[2], concl)
        self.assertEqual(self.st["landed"], [])
        self.findings["3"] = (1, "#3 findings gate: failure", "")
        self.assertEqual(self.run_cmd(SL.cmd_land_without, "s1", [3])[0], 0)

    def test_pr_check_reasons_are_classified_verdict_or_transient(self):
        verdicts = ("ledger hold pr:3 is set", "no ledger approve at head abc", THREADS, "ci-red: ejected at this head",
                    "ci-red label with no ejection record: not re-stacked", "not an open non-draft PR into main (x)",
                    "metadata checks at head: no-trailers:failure")
        transient = ("pr-coordinator --proof-check failed", "mergeable=UNKNOWN", "mergeable=CONFLICTING",
                     "metadata checks at head: no-trailers:pending", "metadata checks at head: a:missing, b:cancelled",
                     "something new")
        self.assertTrue(all(SL.reason_is_verdict(w) for w in verdicts))
        self.assertFalse(any(SL.reason_is_verdict(w) for w in transient))

    def test_a_transient_pr_check_is_not_ejectable_but_a_verdict_beside_it_is(self):
        self.checks[3] = ["pr-coordinator --proof-check failed", "metadata checks at head: a:pending"]
        self.assertIn("not a gate verdict", self.run_cmd(SL.cmd_land_without, "s1", [3])[2])
        self.checks[3] = ["pr-coordinator --proof-check failed", "no ledger approve at head abc"]
        self.assertEqual(self.run_cmd(SL.cmd_land_without, "s1", [3])[0], 0)

    def test_overlap_co_ejection_is_transitive_to_a_fixpoint(self):
        self.heads[3] = "moved"
        self.files = {1: {"y.py"}, 2: {"x.py", "y.py"}, 3: {"x.py"}, 4: {"d.py"}}     # 3~2 (x), 2~1 (y): 1 only via 2
        rc, out, _ = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertEqual((rc, self.st["landed"]), (0, [4]))
        self.assertIn("EJECTED #2 (not landed): overlap: shares changed file(s) with ejected #3: x.py", out)
        self.assertIn("EJECTED #1 (not landed): overlap: shares changed file(s) with ejected #2: y.py", out)
        self.assertEqual(self.st["partial_landed"]["culprits"], [1, 2, 3])

    def test_the_refusing_member_rides_the_system_exit_not_a_global(self):
        self.heads[3] = "moved"
        for only, want in ((None, 3), ({1, 3}, None)):
            with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
                SL.member_gates(self.st, only, False)
            self.assertEqual(cm.exception.refused, want)
        self.assertFalse(hasattr(SL, "_FIRST_REFUSED"))

    def test_an_interrupt_after_the_first_merge_leaves_the_untested_mark(self):
        self.heads[3] = "moved"
        real = self.land_one

        def interrupted(st, s, tree_check=True):
            if s["pr"] == 2:
                raise KeyboardInterrupt
            real(st, s, tree_check)
        SL.land_one = interrupted
        with self.assertRaises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
            SL.cmd_land_without("s1", [3])
        self.assertEqual((self.st["landed"], self.marked), ([1], ["s1"]))

    def test_a_resumed_stack_is_reconciled_first(self):
        self.st["landed"] = [1]
        self.heads[3] = "moved"
        self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertIn(("reconcile",), self.calls)
        self.calls.clear()
        self.st.update(landed=[], partial_landed=None)
        self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertNotIn(("reconcile",), self.calls)

    def test_ejected_prs_get_a_durable_comment_only_once_something_landed(self):
        self.heads[3] = "moved"
        self.run_cmd(SL.cmd_land_without, "s1", [3])
        comments = [a for a in self.calls if a[:3] == ("gh", "pr", "comment")]
        self.assertEqual([a[3] for a in comments], ["3"])
        self.assertIn("Not landed with stack s1: head-moved", comments[0][-1])
        self.assertNotIn("ci-red", " ".join(" ".join(map(str, a)) for a in self.calls))
        self.calls.clear()
        SL.land_one = lambda st, s, tree_check=True: "#1 refused by gate merge: boom"
        _, out, _ = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertNotIn("EJECTED", out)
        self.assertEqual([a for a in self.calls if a[:3] == ("gh", "pr", "comment")], [])

    def test_a_failed_ejection_comment_is_reported_and_fails_the_rc(self):
        self.heads[3], self.comment_rc = "moved", 1
        rc, out, _ = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertEqual((rc, self.st["landed"]), (1, [1, 2, 4]))
        self.assertIn("EJECT NOTE FAILED: comment on #3", out)

    def test_a_timeout_probing_a_named_member_is_a_named_refusal(self):
        import subprocess
        real = SL.member_refusal

        def slow(s):
            if s["pr"] == 3:
                raise subprocess.TimeoutExpired(["gh", "api"], 60)
            return real(s)
        with mock.patch.object(SL, "member_refusal", slow):
            rc, _, err = self.run_cmd(SL.cmd_land_without, "s1", [3])
        self.assertEqual((rc, self.st["landed"]), (1, []))
        self.assertIn("refused by gate step-timeout", err)
        self.assertIn("probing #3", err)

    def test_a_plain_land_refusal_prints_the_exact_without_command(self):
        self.heads[3] = "moved"
        self.checks[4] = [THREADS]
        rc, _, err = self.run_cmd(SL.cmd_land, "s1")
        self.assertEqual(rc, 1)
        self.assertIn("refused by gate head-moved: #3", err)
        self.assertIn("if the others pass: stack-land --land s1 --without 3,4", err)
        self.assertEqual(self.run_cmd(SL.cmd_land, "s1")[2].count("--without"), 1)
        self.assertEqual(self.edits("--remove-label"), [])

    def test_no_hint_when_no_member_passes_when_untested_blocks_or_the_failure_is_a_tool_error(self):
        for n in (1, 2, 3, 4):
            self.heads[n] = "moved"
        self.assertNotIn("--without", self.run_cmd(SL.cmd_land, "s1")[2])      # nobody left to land
        self.heads.clear()
        self.heads[3] = "moved"
        SL.untested_since = lambda: "s0"
        self.assertNotIn("--without", self.run_cmd(SL.cmd_land, "s1")[2])
        SL.untested_since = lambda: ""
        self.heads.clear()
        self.findings["2"] = (1, "tool exploded", "")
        err = self.run_cmd(SL.cmd_land, "s1")[2]
        self.assertIn("refused by gate findings-gate: #2", err)
        self.assertNotIn("--without", err)

    def test_a_timeout_in_the_hint_pass_drops_the_hint_never_the_refusal(self):
        import subprocess
        self.heads[3] = "moved"
        calls = []
        real = SL.member_refusal

        def slow(s, **kw):
            calls.append(s["pr"])
            if len(calls) > 3:                          # the first refusal (members 1..3) was fine; the hint pass dies
                raise subprocess.TimeoutExpired(["gh", "api"], 60)
            return real(s, **kw)
        with mock.patch.object(SL, "member_refusal", slow):
            rc, _, err = self.run_cmd(SL.cmd_land, "s1")
        self.assertEqual(rc, 1)
        self.assertIn("refused by gate head-moved: #3", err)
        self.assertNotIn("--without", err)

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

    def test_the_flag_needs_land_and_excludes_partial_and_split(self):
        ap = SL.build_parser()
        for argv in (["--status", "s1", "--without", "3"], ["--land", "s1", "--partial", "--without", "3"],
                     ["--split", "s1", "--without", "3"], ["--split", "s1", "--partial"]):
            with mock.patch.object(SL, "try_lock", return_value=None), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    SL.dispatch(ap, ap.parse_args(argv))

    def test_an_empty_without_reaches_the_parse_error(self):
        ap = SL.build_parser()
        with mock.patch.object(SL, "try_lock", return_value=object()), \
                mock.patch.object(SL, "cmd_land_without") as c, contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit):
                SL.dispatch(ap, ap.parse_args(["--land", "s1", "--without", ""]))
        c.assert_not_called()
        self.assertIn("at least one PR number", err.getvalue())

    def test_land_without_dispatches(self):
        ap = SL.build_parser()
        with mock.patch.object(SL, "try_lock", return_value=object()), \
                mock.patch.object(SL, "cmd_land_without", return_value=0) as c:
            self.assertEqual(SL.dispatch(ap, ap.parse_args(["--land", "s1", "--without", "3,4"])), 0)
        c.assert_called_once_with("s1", [3, 4])


if __name__ == "__main__":
    unittest.main()
