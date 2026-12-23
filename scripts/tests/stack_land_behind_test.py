"""stack-land --land on a green stack whose base is behind main (#224): lands when main moved ONLY by landed stacks
whose files are disjoint from every member's, marks main untested, follows the #223 untested-mark rules; anything else
is the plain main-moved refusal. git, gh and pr-coordinator are faked; stack state files live in the sandbox."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, json, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_bh", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_bh", loader))
loader.exec_module(SL)
REAL_CLEANUP = SL.land_cleanup
NAMES = ("stack_in_flight", "load", "ensure_scratch", "run_info", "live_main", "pr_facts", "check_pr", "save",
         "mark_untested", "git", "untested_since", "clear_untested", "member_files", "merge_refusal",
         "merge_pr", "merged_checks",
         "land_cleanup", "reconcile_merged", "freeze_heads", "restore_labels", "chained_base_reached",
         "retire_stack", "stack_tips", "warn_out", "satellite_problem")


class FakePC:
    def step_deadline(self, secs): return contextlib.nullcontext()
    def sh_rc(self, *a, **kw): return (0, "ok", "")


class Behind(unittest.TestCase):
    def setUp(self):
        _sandbox.fake_ledger(self, SL)
        self.st = {"id": "s2", "landed": [], "tip": "tip", "base": "base", "tip_tree": "tt",
                   "prs": [{"pr": n, "head": f"h{n}", "tree": f"t{n}"} for n in (11, 12)]}
        self.other = {"id": "s1", "landed": [1, 2],
                      "prs": [{"pr": 1, "head": "h1"}, {"pr": 2, "head": "h2"}, {"pr": 3, "head": "h3"}]}
        saved = {k: getattr(SL, k) for k in NAMES}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        self.addCleanup(SL._PC.__setitem__, slice(None), list(SL._PC))
        SL._PC[:] = [FakePC()]
        self.addCleanup(lambda: [f.unlink() for f in SL.STATE.glob("s?.json")])
        SL.stack_in_flight = lambda x: False
        (SL.STATE / "s1.json").write_text(json.dumps(self.other), encoding="utf-8")
        self.log = [("a1", "base", "h1"), ("a2", "a1", "h2")]      # first-parent commits, oldest first: (sha, p1, p2)
        self.main_files, self.fetch_rc, self.ancestor_rc = "x.py\n", 0, 0
        self.marked, self.merged, self.mark = [], [], ""
        self.after_log = [("c1", "a2", "h11"), ("c2", "c1", "h12")]      # after the landing: chain_start..main
        self.after_files, self.ranges, self.saves = "m11.py\nm12.py\n", [], []
        self.files = {11: {"m11.py"}, 12: {"m12.py"}}
        SL.load, SL.ensure_scratch, SL.live_main = lambda sid: self.st, lambda: None, lambda: "a2"
        SL.run_info = lambda st: ("completed", "success", "tip", "")
        SL.pr_facts = lambda n: {"headRefOid": f"h{n}", "labels": [], "mergeable": "MERGEABLE"}
        SL.satellite_problem = lambda st, excuse=None: (None, "", False)      # the satellite gate (#253) has its own test file
        SL.check_pr = lambda n, f=None, metadata=False: []
        SL.save, SL.mark_untested, SL.git = lambda st: None, self.marked.append, self.git
        SL.untested_since, SL.clear_untested = lambda: self.mark, lambda st: None
        SL.member_files, SL.reconcile_merged = lambda st: self.files, lambda st: None
        SL.freeze_heads, SL.restore_labels = lambda st, had: None, lambda st, had: ([], [])
        SL.chained_base_reached = lambda st, live: False
        self.retired = []
        SL.retire_stack = lambda st, tips, why: self.retired.append(why) or []
        SL.stack_tips, SL.warn_out = lambda st: {}, lambda w: None
        SL.merge_refusal, SL.merge_pr = lambda s, e: "", lambda n, h: None
        SL.merged_checks = lambda st, s, n, tree_check=True: self.merged.append((n, tree_check))
        SL.land_cleanup = lambda st, warn, slow=None: None

    def git(self, *a, **kw):
        if a[0] == "fetch":
            return self.fetch_rc, "", ""
        if a[:2] == ("rev-parse", "origin/main"):
            return 0, "a2", ""
        if a[:2] == ("merge-base", "--is-ancestor"):
            return self.ancestor_rc, "", ""
        if a[0] == "rev-list":
            return 0, "\n".join(" ".join(r) for r in self.rev_list(a[-1])), ""
        if a[0] == "diff":
            return 0, (self.after_files if a[-1].endswith("..c2") else self.main_files), ""
        return 0, "", ""

    def rev_list(self, rng):
        """The pre-landing log, or (a range ending at our last merge `c2`) the after-landing log cut at that merge."""
        if not rng.endswith("..c2"):
            return self.log
        self.ranges.append(rng)
        shas = [r[0] for r in self.after_log]
        return self.after_log[:shas.index("c2") + 1] if "c2" in shas else self.after_log

    def land(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = SL.cmd_land("s2")
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def test_two_disjoint_stacks_the_second_lands_untested_without_a_tree_check(self):
        rc, _, _ = self.land()
        self.assertEqual((rc, self.st["landed"], self.marked), (0, [11, 12], ["s2"]))
        self.assertEqual(self.st["chain_start"], "a2")             # merges expect main where the first stack left it
        self.assertEqual(self.merged, [(11, False), (12, False)])

    def test_a_stack_at_its_base_is_unchanged(self):
        SL.live_main = lambda: "base"
        rc, _, _ = self.land()
        self.assertEqual((rc, self.marked, self.merged), (0, [], [(11, True), (12, True)]))
        self.assertNotIn("behind_landed", self.st)

    def test_a_non_stack_commit_on_main_refuses_main_moved(self):
        for log in ([("a1", "base", "h1"), ("a2", "a1", "zzz")],           # a merge of an unknown head
                    [("a1", "base", "h1"), ("a2", "a1")],                  # a direct commit (one parent)
                    [("a1", "base", "h1", "h2")],                           # octopus
                    []):
            self.log = log
            rc, _, err = self.land()
            self.assertEqual((rc, self.st["landed"]), (1, []))
            self.assertIn("refused by gate main-moved: main is not at the stack base, rebuild", err)

    def test_a_definite_main_moved_verdict_retires_the_stack_so_its_members_rebuild(self):
        self.log = [("a1", "base", "h1"), ("a2", "a1", "zzz")]
        rc, out, err = self.land()
        self.assertEqual((rc, self.st["landed"]), (1, []))
        self.assertEqual(self.retired, ["main moved before landing: main holds commits that are not merges of "
                                        "landed stack members"])
        self.assertIn("stack s2 retired: main moved before landing", out)
        self.assertIn("refused by gate main-moved", err)
        self.retired.clear()
        self.log, self.main_files = [("a1", "base", "h1"), ("a2", "a1", "h2")], "m12.py\n"
        self.land()
        self.assertEqual(len(self.retired), 1)
        self.assertIn("overlap the members' files", self.retired[0])
        self.retired.clear()
        self.ancestor_rc = 1
        self.land()
        self.assertIn("not an ancestor", self.retired[0])

    def test_a_transient_read_failure_never_retires(self):
        self.fetch_rc = 1
        self.assertEqual(self.land()[0], 1)
        self.fetch_rc, self.ancestor_rc = 0, 2
        self.assertEqual(self.land()[0], 1)
        self.ancestor_rc = 0
        SL.live_main = lambda: "a3"                                     # main moved while it was read
        self.mark = ""
        self.assertEqual(self.land()[0], 1)
        self.assertEqual(self.retired, [])
        real = self.git
        SL.git = lambda *a, **k: (1, "", "boom") if a[0] in ("rev-list", "diff") else real(*a, **k)
        SL.live_main = lambda: "a2"
        self.assertEqual(self.land()[0], 1)
        self.assertEqual(self.retired, [])

    def test_a_partly_landed_stack_is_never_retired_by_the_main_moved_gate(self):
        self.st["landed"] = [11]
        self.log = [("a1", "base", "zzz")]
        self.land()
        self.assertEqual(self.retired, [])

    def test_the_landed_stacks_must_be_recorded_landed(self):
        self.other["landed"] = [1]                                    # #2's head is not recorded as landed
        (SL.STATE / "s1.json").write_text(json.dumps(self.other), encoding="utf-8")
        rc, _, err = self.land()
        self.assertEqual(rc, 1)
        self.assertIn("main-moved", err)

    def test_files_overlapping_a_member_refuse(self):
        self.main_files = "m12.py\nx.py\n"
        rc, _, err = self.land()
        self.assertEqual((rc, self.st["landed"]), (1, []))
        self.assertIn("main's changes overlap the members' files: m12.py", err)

    def test_unreadable_main_or_a_non_ancestor_base_refuse(self):
        self.fetch_rc = 1
        self.assertIn("main-moved", self.land()[2])
        self.fetch_rc, self.ancestor_rc = 0, 1
        self.assertIn("the stack base is not an ancestor of main", self.land()[2])

    def test_a_foreign_untested_mark_refuses_the_verifying_stacks_does_not(self):
        self.mark = "s0"
        rc, out, err = self.land()
        self.assertEqual(rc, 1)
        self.assertIn("another stack's untested-main mark (s0) is pending", err)
        self.assertIn("stack s2 retired", out)     # #260: a rebuild-only refusal retires the stack in the same call
        self.st["verifies_partial"] = "s0"
        rc, _, _ = self.land()
        self.assertEqual((rc, self.st["landed"], self.marked), (0, [11, 12], ["s2"]))

    def verifier(self, in_flight):
        v = {"id": "s3", "verifies_partial": "s0", "landed": [], "prs": [{"pr": 99, "head": "h99"}]}
        (SL.STATE / "s3.json").write_text(json.dumps(v), encoding="utf-8")
        SL.stack_in_flight = lambda x: in_flight and x.get("id") == "s3"

    def test_a_mark_whose_verifier_is_in_flight_waits_and_is_not_retired(self):       # #260 (a)
        self.mark = "s0"
        self.verifier(True)
        rc, out, err = self.land()
        self.assertEqual((rc, self.retired), (1, []))
        self.assertIn("untested-main mark (s0) is pending", err)

    def test_a_mark_no_stack_verifies_retires_the_waiting_stack(self):                # #260 (b)
        self.mark = "s0"
        self.verifier(False)
        rc, out, _ = self.land()
        self.assertEqual(rc, 1)
        self.assertEqual(len(self.retired), 1)
        self.assertIn("stack s2 retired", out)

    def test_the_waiting_stack_lands_once_the_verifier_cleared_the_mark(self):        # #260 (c)
        self.mark = "s0"
        self.verifier(True)
        self.assertEqual((self.land()[0], self.retired), (1, []))
        self.mark = ""                                    # the verifying stack landed green and cleared the mark
        rc, _, _ = self.land()
        self.assertEqual((rc, self.st["landed"], self.retired), (0, [11, 12], []))

    def cleanup(self, behind=True, landed=(11, 12)):
        st = {"id": "s2", "landed": list(landed), "tip_tree": "tt", "behind_landed": behind, "chain_start": "a2",
              "expected_main": "c2", "prs": self.st["prs"]}
        with mock.patch.object(SL, "cleanup_main_tree", return_value="other"), \
                mock.patch.object(SL, "unhold_merged"), mock.patch.object(SL, "delete_stack_branch"), \
                mock.patch.object(SL, "end_stack", return_value=[]), mock.patch.object(SL, "start_scan"):
            return REAL_CLEANUP(st, [])

    def test_a_clean_behind_landing_passes_the_cleanup_verification(self):
        self.assertIsNone(self.cleanup())

    def test_the_cleanup_refuses_commits_or_files_the_landing_does_not_account_for(self):
        self.after_log = [("c1", "a2", "h11"), ("c9", "c1", "zzz"), ("c2", "c9", "h12")]     # a foreign merge between
        why = self.cleanup()
        self.assertIn("refused by gate cleanup-tree-check", why)
        self.assertIn("not exactly the landed members' merges", why)
        self.assertIn("main STAYS marked untested", why)
        self.after_log = [("c1", "a2", "h11")]                                              # a member merge missing
        self.assertIn("not exactly", self.cleanup())
        self.after_log = [("c1", "a2", "h11"), ("c2", "c1", "h12")]
        self.after_files = "m11.py\nm12.py\nsurprise.py\n"
        self.assertIn("not within the landed members' files: surprise.py", self.cleanup())

    def test_main_moving_on_after_the_landing_does_not_fail_the_cleanup(self):
        self.after_log += [("c3", "c2", "zzz")]                      # a later, unrelated commit on main
        self.after_files = "m11.py\nm12.py\n"
        self.assertIsNone(self.cleanup())
        self.assertEqual(self.ranges, ["a2..c2"])                    # bounded by OUR last merge, not origin/main

    def test_a_missing_or_stale_expected_main_refuses_the_cleanup(self):
        for st_patch in ({"expected_main": ""}, {"expected_main_stale": True}):
            with mock.patch.object(SL, "behind_landing_problem", wraps=SL.behind_landing_problem):
                st = {"id": "s2", "landed": [11, 12], "behind_landed": True, "chain_start": "a2",
                      "expected_main": "c2", "prs": self.st["prs"], **st_patch}
                self.assertIn("not recorded", SL.behind_landing_problem(st))

    def test_a_rerun_straight_to_cleanup_writes_the_mark_a_failed_first_write_missed(self):
        SL.mark_untested = self.marked.append
        SL.save = lambda st: self.saves.append(st.get("untested_marked"))
        st = {"id": "s2", "landed": [11, 12], "untested_landing": True, "tip_tree": "tt", "behind_landed": False,
              "prs": self.st["prs"]}
        with mock.patch.object(SL, "cleanup_main_tree", return_value="tt"), mock.patch.object(SL, "unhold_merged"), \
                mock.patch.object(SL, "delete_stack_branch"), mock.patch.object(SL, "end_stack", return_value=[]), \
                mock.patch.object(SL, "start_scan"):
            self.assertIsNone(REAL_CLEANUP(st, []))
            REAL_CLEANUP(st, [])                                         # marked once only
            st2 = dict(st, landed=[], untested_marked=False)
            REAL_CLEANUP(st2, [])                                        # nothing landed: no mark
        self.assertEqual((self.marked, self.saves), (["s2"], [True]))

    def test_a_missing_parent_state_file_waits(self):
        self.assertFalse(SL.parent_finished("nosuch"))

    def test_a_stack_not_behind_main_keeps_the_tree_check(self):
        self.assertIn("main's tree != stack tip tree", self.cleanup(behind=False))

    def test_a_chained_child_waiting_for_its_parent_is_refused_not_retired(self):
        self.st["parent"] = "p0"
        self.log = [("a1", "base", "zzz")]
        rc, out, err = self.land()
        self.assertEqual((rc, self.retired, self.st["landed"]), (1, [], []))
        self.assertIn("waits for the parent's landing", err)
        self.assertNotIn("retired", out)
        self.ancestor_rc = 1                                            # the parent's tip is never an ancestor of main
        self.land()
        self.assertEqual(self.retired, [])

    def test_a_chained_child_whose_parent_is_fully_landed_or_retired_is_retired_like_an_unchained_one(self):
        self.st["parent"] = "p0"
        self.log = [("a1", "base", "zzz")]
        for state in ({"prs": [{"pr": 1}], "landed": [1]}, {"prs": [{"pr": 1}], "landed": [], "retired": {"done": 1}}):
            self.retired.clear()
            (SL.STATE / "p0.json").write_text(json.dumps(state), encoding="utf-8")
            rc, out, err = self.land()
            self.assertEqual((rc, self.st["landed"]), (1, []))
            self.assertEqual(len(self.retired), 1)
            self.assertIn("main moved before landing", self.retired[0])
            self.assertNotIn("waits for the parent", err)
        self.addCleanup((SL.STATE / "p0.json").unlink)
        (SL.STATE / "p0.json").write_text(json.dumps({"prs": [{"pr": 1}], "landed": []}), encoding="utf-8")
        self.retired.clear()
        self.assertIn("waits for the parent", self.land()[2])             # a live parent: still waits
        self.assertEqual(self.retired, [])

    def test_a_failing_mark_write_cannot_lose_the_merged_record(self):
        saved = []
        SL.save = lambda st: saved.append(list(st["landed"]))
        SL.mark_untested = lambda st: (_ for _ in ()).throw(OSError("disk full"))
        with self.assertRaises(OSError), contextlib.redirect_stdout(io.StringIO()):
            SL.cmd_land("s2")
        self.assertIn([11], saved)                                    # #11's merge was persisted before the mark
        self.assertEqual(self.st["landed"], [11])

    def test_an_interrupt_after_the_first_merge_leaves_the_untested_mark(self):
        def merge(n, head):
            if n == 12:
                raise KeyboardInterrupt
        SL.merge_pr = merge
        with self.assertRaises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
            SL.cmd_land("s2")
        self.assertEqual((self.st["landed"], self.marked), ([11], ["s2"]))


if __name__ == "__main__":
    unittest.main()
