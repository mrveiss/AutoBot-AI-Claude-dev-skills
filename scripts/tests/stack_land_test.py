"""stack-land --land (#96): labels are removed only to freeze syncs and put back on every PR that did not merge; each
refusal names its gate. gh and the pr-coordinator module are faked; nothing touches git or GitHub."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_t", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_t", loader))
loader.exec_module(SL)


class FakePC:
    def __init__(self, test): self.t = test
    def step_deadline(self, secs): return contextlib.nullcontext()
    def sh_rc(self, *a, **kw):
        self.t.calls.append(a)
        if "--findings-gate" in a:
            return self.t.findings
        return self.t.rc_for(a)


class Land(unittest.TestCase):
    def setUp(self):
        _sandbox.fake_ledger(self, SL)
        self.calls, self.findings, self.merge_fail, self.rc_fail = [], (0, "ok", ""), set(), set()
        self.st = {"id": "s1", "prs": [{"pr": n, "head": f"h{n}", "tree": "t"} for n in (1, 2, 3)], "landed": []}
        saved = {k: getattr(SL, k) for k in ("load", "ensure_scratch", "run_info", "live_main", "pr_facts", "check_pr",
                                              "land_one", "land_cleanup", "_PC", "start_scan")}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        SL.load, SL.ensure_scratch, SL.live_main = lambda sid: self.st, lambda: None, lambda: "base"
        SL.run_info = lambda st: ("completed", "success", "tip", "")
        self.st.update(tip="tip", base="base")
        SL.pr_facts = lambda n: {"headRefOid": f"h{n}", "labels": [{"name": "land-next"}]}
        SL.check_pr = lambda n, f=None, metadata=False: []
        SL.land_one = self.land_one
        self.real_cleanup = saved["land_cleanup"]
        saved["git"] = SL.git
        SL.land_cleanup = lambda st, warn, slow=None: None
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
        SL.check_pr = lambda n, f=None, metadata=False: ["no ledger approve at head"]
        self.assertIn("gate pr-checks: #1: no ledger approve", self.refusal())
        SL.check_pr, SL.live_main = (lambda n, f=None, metadata=False: []), (lambda: "moved")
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
        self.rc_fail = {"unhold ci-slot:1"}
        SL.start_scan = lambda st, slow: None
        rc, out = self.land_output()
        self.assertEqual(rc, 1)
        for named in ("unhold ci-slot:1", "git push --delete stack/s1"):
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
        SL._PC[:] = [type("PC", (), {"sh_rc": lambda _, *a, **kw: self.calls.append(a) or (0, "", "")})()]
        self.st = {"base": "base", "landed": []}
        self.step = {"pr": 5, "head": "h5", "tree": "t1"}

    def test_landed_before_the_tree_check_so_a_failure_never_relabels_a_merged_pr(self):
        self.tree = "other"
        why = SL.land_one(self.st, self.step)
        self.assertIn("merged, then refused by gate tree-check", why)
        self.assertEqual(self.st["landed"], [5])

    def test_a_landed_member_loses_its_stale_red_label(self):
        self.assertIsNone(SL.land_one(self.st, self.step))
        self.assertIn(("gh", "pr", "edit", "5", "--repo", SL.REPO, "--remove-label", "ci-red"), self.calls)

    def test_any_exception_from_the_label_call_is_a_warning_and_the_land_goes_on(self):
        def boom(_, *a, **kw):
            if "--remove-label" in a:
                raise OSError("gh vanished")
            return (0, "", "")
        SL._PC[:] = [type("PC", (), {"sh_rc": boom})()]
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertIsNone(SL.land_one(self.st, self.step))
        self.assertIn("OSError: gh vanished", err.getvalue())

    def test_a_failing_label_removal_is_a_warning_not_a_land_failure(self):
        SL._PC[:] = [type("PC", (), {"sh_rc": lambda _, *a, **kw: (1, "", "boom") if "--remove-label" in a
                                     else (0, "", "")})()]
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertIsNone(SL.land_one(self.st, self.step))
        self.assertIn("could not remove `ci-red` from #5", err.getvalue())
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


class PreflightDefault(unittest.TestCase):
    """stack-land has no PREFLIGHT parse of its own: it reads pr-coordinator's, so the two can never disagree."""
    def test_default_is_the_coordinators_and_is_on(self):
        self.assertTrue(self.fresh().PREFLIGHT)
        self.assertTrue(hasattr(SL.pc(), "PREFLIGHT"))   # the one flag stack-land reads

    @staticmethod
    def fresh(**env):
        import os
        from unittest import mock
        ld = importlib.machinery.SourceFileLoader("pc_fresh_sl", str(Path(PATH).parent / "pr-coordinator"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc_fresh_sl", ld))
        with mock.patch.dict(os.environ, env):
            ld.exec_module(mod)
        return mod

    def test_env_zero_restores_the_legacy_gate_via_the_coordinator(self):
        self.assertFalse(self.fresh(PR_COORDINATOR_PREFLIGHT="0").PREFLIGHT)



class PreflightCarry(unittest.TestCase):
    """Pre-flight carry across pure-sync merges: chain h2 -> h1 -> h0 (first parents); runs only where listed."""
    CHAIN = {"h2": "h1", "h1": "h0", "h0": "h_1"}

    def setUp(self):
        self.green, self.runs, self.sync, self.same = True, {"h0"}, True, True
        saved = {k: getattr(SL, k) for k in ("check_rows", "first_parent", "preflight_problems", "pc", "CARRY_MAX")}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        outer = self
        SL.first_parent = lambda sha: outer.CHAIN.get(sha, "")
        SL.check_rows = lambda sha: [(1, "short-check", "completed", "x")] if sha in outer.runs else []
        SL.preflight_problems = lambda sha: [] if outer.green else ["short-check:failure"]
        pcm = SL.pc()      # the ONE implementation lives in pr-coordinator; only its readers are stubbed
        for k, v in dict(PREFLIGHT_ALLOW=("short-check",), _walk_carries=lambda a, b: outer.sync,
                         _same_patch=lambda a, b, pr=None: outer.same).items():
            m = mock.patch.object(pcm, k, v)
            m.start()
            self.addCleanup(m.stop)

    def test_carry_across_one_sync_merge(self):
        self.runs = {"h1"}
        self.assertEqual(SL.carried_preflight(5, "h2"), "h1")

    def test_carry_across_two_sync_merges(self):
        self.assertEqual(SL.carried_preflight(5, "h2"), "h0")

    def test_no_carry_across_a_content_commit(self):
        self.sync = False
        self.assertEqual(SL.carried_preflight(5, "h2"), "")
        self.sync, self.same = True, False
        self.assertEqual(SL.carried_preflight(5, "h2"), "")

    def test_no_carry_when_the_earlier_preflight_failed(self):
        self.green = False
        self.assertEqual(SL.carried_preflight(5, "h2"), "")

    def test_bound_stops_the_walk(self):
        SL.CARRY_MAX = 1
        self.assertEqual(SL.carried_preflight(5, "h2"), "")


if __name__ == "__main__":
    unittest.main()


class TsvRows(unittest.TestCase):
    """dev-skills#103: an in-progress run's empty conclusion is the last field; stripping drops its tab."""
    def setUp(self):
        loader = importlib.machinery.SourceFileLoader("pc_tsv", str(Path(PATH).with_name("pr-coordinator")))
        self.pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc_tsv", loader))
        loader.exec_module(self.pc)       # this branch's pr-coordinator, not the installed one SL.pc() loads

    def test_trailing_empty_field_is_padded(self):
        self.assertEqual(self.pc.tsv_rows("1\ta\tcompleted\tsuccess\n2\tb\tin_progress", 4),
                         [["1", "a", "completed", "success"], ["2", "b", "in_progress", ""]])

    def test_tab_free_name_keeps_four_fields(self):
        self.assertEqual(self.pc.tsv_rows("3\tc\tqueued\t", 4), [["3", "c", "queued", ""]])


class Preflight(unittest.TestCase):
    """Owner 2026-12-08 option B: per-PR gate is the pre-flight allowlist only; the full suite runs once, on the stack.
    AutoBot-AI#22911: under tier=preflight the full-suite gate contexts fail closed (red by design), never read."""
    def setUp(self):
        self.rows = []
        saved = {k: getattr(SL, k) for k in ("check_rows", "_PC")}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        self.addCleanup(SL._PC.__setitem__, slice(None), list(SL._PC))
        pc_loader = importlib.machinery.SourceFileLoader("pc_pf", str(Path(PATH).with_name("pr-coordinator")))
        real = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc_pf", pc_loader))
        pc_loader.exec_module(real)
        real.PREFLIGHT = real.PER_PR_CI = True
        SL._PC[:] = [real]
        SL.check_rows = lambda head: self.rows

    def allow_green(self):
        return [(i, n, "completed", "success") for i, n in enumerate(SL.pc().PREFLIGHT_ALLOW)]

    def test_green_allowlist_passes_even_with_fail_closed_gates_red(self):
        self.rows = self.allow_green() + [(90, "python-suite", "completed", "failure"),
                                          (91, "smoke-test", "completed", "failure")]
        self.assertEqual(SL.preflight_problems("h"), [])

    def test_missing_pending_and_red_are_named(self):
        self.rows = [(1, "short-check", "in_progress", ""), (2, "code-quality", "completed", "failure")]
        self.assertEqual(SL.preflight_problems("h")[:2], ["short-check:pending", "code-quality:failure"])
        self.rows = [(2, "code-quality", "completed", "skipped")]
        self.assertEqual(len(SL.preflight_problems("h")), 4)       # all four allowlisted contexts missing

    def test_generated_types_failure_stops_but_skipped_or_absent_does_not(self):
        main, slm = SL.GENTYPES_JOBS
        self.rows = self.allow_green() + [(50, main, "completed", "failure"), (51, slm, "completed", "success")]
        self.assertEqual(SL.preflight_problems("h"), [f"{main}:failure"])
        self.rows = self.allow_green() + [(50, main, "completed", "success"), (51, slm, "completed", "timed_out")]
        self.assertEqual(SL.preflight_problems("h"), [f"{slm}:timed_out"])
        self.rows = self.allow_green() + [(50, main, "completed", "skipped"), (51, slm, "completed", "skipped")]
        self.assertEqual(SL.preflight_problems("h"), [])            # predates the change: skipped is not a failure
        self.rows = self.allow_green()
        self.assertEqual(SL.preflight_problems("h"), [])            # absent likewise
        self.rows = self.allow_green() + [(52, "verify-generated-types", "completed", "failure")]
        self.assertEqual(SL.preflight_problems("h"), [])            # the fail-closed stub verdict is never read

    def test_the_other_preflight_guards_stop_on_failure_only(self):
        """#22910: pre-commit, the secret scan, reach and API-contract guards stop a stack like generated-types."""
        for name in SL.PREFLIGHT_GUARD_JOBS:
            self.rows = self.allow_green() + [(60, name, "completed", "failure")]
            self.assertEqual(SL.preflight_problems("h"), [f"{name}:failure"], name)
            self.rows = self.allow_green() + [(60, name, "completed", "skipped")]
            self.assertEqual(SL.preflight_problems("h"), [], name)
            self.rows = self.allow_green() + [(60, name, "in_progress", "")]
            self.assertEqual(SL.preflight_problems("h"), [], name)
        self.rows = self.allow_green() + [(61, "verify-precommit-config", "completed", "failure")]
        self.assertEqual(SL.preflight_problems("h"), [])            # the stub verdict is never read

    def test_metadata_contexts_are_required(self):
        self.rows = [r for r in self.allow_green() if r[1] != "No commit trailers"]
        self.assertEqual(SL.preflight_problems("h"), ["No commit trailers:missing"])

    def test_check_pr_needs_no_full_run_and_reads_no_required_contexts(self):
        self.rows = self.allow_green()
        pcm = SL._PC[0]
        pcm.review_ok = lambda n, f: True
        pcm.sh_rc = lambda *a, **kw: (0, "", "")
        pcm._redis = lambda: type("R", (), {"exists": lambda self, k: 0})()
        saved = (SL.ci_run_ok, SL.context_problems)
        self.addCleanup(lambda: setattr(SL, "ci_run_ok", saved[0]) or setattr(SL, "context_problems", saved[1]))
        SL.ci_run_ok = lambda head: self.fail("the ci.yml run is red by design under pre-flight: must not be required")
        SL.context_problems = lambda head: self.fail("required gate contexts fail closed under pre-flight")
        f = {"state": "OPEN", "isDraft": False, "baseRefName": "main", "mergeable": "MERGEABLE", "headRefOid": "h"}
        self.assertEqual(SL.check_pr(5, f), [])


class RedLabel(unittest.TestCase):
    """check_pr refuses a `ci-red` PR while its ejection record is at the head, or missing."""
    HEAD = "a" * 40

    def setUp(self):
        self.rec = {}
        self.addCleanup(SL._PC.__setitem__, slice(None), list(SL._PC))
        SL._PC[:] = [type("PC", (), {"ci_red_read": lambda s: self.rec})()]

    def facts(self, label=True, head=None):
        return {"headRefOid": head or self.HEAD, "labels": [{"name": "ci-red"}] if label else []}

    def test_unlabelled_pr_is_fine(self):
        self.assertEqual(SL.red_label_problems(5, self.facts(False)), [])

    def test_label_at_the_recorded_head_is_refused(self):
        self.rec = {"5": self.HEAD}
        self.assertIn("no re-stack until a new head", SL.red_label_problems(5, self.facts())[0])

    def test_label_with_no_record_is_refused(self):
        self.assertIn("no ejection record", SL.red_label_problems(5, self.facts())[0])

    def test_label_at_a_new_head_is_not_refused_here(self):
        self.rec = {"5": "b" * 40}
        self.assertEqual(SL.red_label_problems(5, self.facts()), [])

    def test_check_pr_carries_the_refusal(self):
        names = ("pr_facts", "ci_run_ok", "context_problems", "preflight_problems", "thread_problems")
        saved = {k: getattr(SL, k) for k in names}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        f = {**self.facts(), "state": "OPEN", "isDraft": False, "baseRefName": "main", "mergeable": "MERGEABLE"}
        SL._PC[0] = type("PC", (), {"ci_red_read": lambda s: {"5": self.HEAD}, "PREFLIGHT": False,
                                    "PS": SL.pr_state_mod(), "PER_PR_CI": True,
                                    "_redis": lambda s: type("R", (), {"exists": lambda s, k: False})(),
                                    "review_ok": lambda s, n, f: True, "sh_rc": lambda s, *a, **kw: (0, "", "")})()
        SL.ci_run_ok, SL.context_problems = lambda h: True, lambda h: []
        SL.thread_problems = lambda n: []
        self.assertTrue(any("ci-red" in w for w in SL.check_pr(5, f)))

    def test_a_stale_label_does_not_refuse_a_member_of_a_green_stack(self):
        f = {**self.facts(), "headRefOid": "h5"}
        names = ("pr_facts", "check_pr")
        saved = {k: getattr(SL, k) for k in names}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        SL.pr_facts = lambda n: f
        SL.check_pr = lambda n, facts, metadata=False: SL.red_label_problems(n, facts)
        SL._PC[0] = type("PC", (), {"ci_red_read": lambda s: {}, "sh_rc": lambda s, *a, **kw: (0, "", "")})()
        step = {"pr": 5, "head": "h5"}
        self.assertEqual(SL.member_refusal(step)[0], "pr-checks")
        self.assertEqual(SL.member_refusal(step, green=True)[0], None)

    def test_record_red_head_uses_the_shared_writer(self):
        calls = []
        SL._PC[0] = type("PC", (), {"ci_red_record": lambda s, n, h: calls.append((n, h))})()
        SL.record_red_head(5, self.HEAD)
        self.assertEqual(calls, [(5, self.HEAD)])


class Split(unittest.TestCase):
    """Bisecting a red stack: probes are prefixes, strict order, the green prefix lands, the culprit is labelled."""
    def setUp(self):
        _sandbox.fake_ledger(self, SL)
        self.calls, self.runs, self.landed_subs, self.reruns, self.deleted = [], {}, [], [], []
        names = ("load", "save", "run_info", "failing_jobs", "git", "dispatch_stack", "cmd_land", "_PC", "rerun_run",
                 "main_ci_why", "record_red_head")
        saved = {k: getattr(SL, k) for k in names}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        self.addCleanup(SL._PC.__setitem__, slice(None), list(SL._PC))
        self.states, self.main_ok, self.land_only, self.fail_marker, self.git_rc = {}, True, None, None, {}
        self.st = {"id": "s", "base": "b", "branch": "stack/s", "run_id": 100, "landed": [], "tip": "t4",
                   "rerun": True, "prs": [{"pr": 10 + i, "head": f"h{i}", "merge_sha": f"m{i}", "tree": f"t{i}"}
                                          for i in range(4)]}
        SL.load = lambda sid: self.states.get(sid, self.st)
        SL.save = lambda st: self.states.__setitem__(st["id"], st)
        SL.run_info = lambda st: self.runs[st["run_id"]]
        SL.failing_jobs = lambda rid: [f"job{rid}"]
        SL.git = self.fake_git
        SL.dispatch_stack = self.dispatch
        SL.cmd_land = self.cmd_land
        SL.rerun_run = lambda rid: self.reruns.append(rid)
        SL.main_ci_why = lambda sha: "" if self.main_ok else "main red at b (latest ci.yml run: failure)"
        SL.record_red_head = lambda n, head: self.calls.append(("record", n, head))
        SL._PC[:] = [type("PC", (), {"sh_rc": lambda s, *a, **kw: self.fake_rc(a)})()]
        self.runs[100] = ("completed", "failure", "t4", "")

    def fake_rc(self, a):
        self.calls.append(a)
        if a[:3] == ("gh", "label", "list"):
            return (0, "" if self.fail_marker != "labelexists" else "ci-red", "")
        bad = self.fail_marker and self.fail_marker in " ".join(a)
        return (1, "", "denied") if bad else (0, "", "")

    def fake_git(self, *a, **k):
        self.calls.append(("git",) + a)
        if a[:2] == ("push", "origin") and "--delete" in a:
            self.deleted.append(a[-1])
            return self.git_rc.get(a[-1], (0, "", ""))
        if a[:1] == ("ls-remote",):    # the remote still holds exactly what stack-land pushed (#183)
            br = a[-1].replace("refs/heads/", "")
            return (0, f"{SL.stack_tips(self.states.get('s', self.st)).get(br, '')}\t{a[-1]}", "")
        return (0, "", "")

    def dispatch(self, sid, tip, base, branch=None, ours=False, prs=()):
        self.calls.append(("dispatch", branch))
        return 200 + len(self.calls)

    def cmd_land(self, sid):
        self.landed_subs.append(sid)
        if self.land_only == "die":
            raise SystemExit("refused by gate")
        prs = [s["pr"] for s in self.states[sid]["prs"]]
        self.states[sid]["landed"] = prs if self.land_only is None else prs[:self.land_only]
        return 0 if self.land_only is None else 1

    def probe_runs(self):
        return {m: p["run_id"] for m, p in self.st["bisect"]["probes"].items()}

    def finish_probe(self, m, concl, flaky=False):
        """Complete probe m with `concl`; a red probe is re-run once first, so it needs a second red read."""
        rid = self.probe_runs()[str(m)]
        self.runs[rid] = ("completed", concl, "x", "")
        if concl == "failure":
            self.assertEqual(SL.cmd_split("s"), 2)                  # re-run once, not counted yet
            self.assertEqual(self.reruns[-1], rid)
            self.runs[rid] = ("completed", "success" if flaky else "failure", "x", "")
        return SL.cmd_split("s")

    def test_first_step_probes_the_half_prefix(self):
        self.assertEqual(SL.cmd_split("s"), 2)
        self.assertEqual(list(self.st["bisect"]["probes"]), ["2"])
        self.assertIn(("dispatch", "stack/s-p2"), self.calls)

    def test_waits_while_a_probe_runs(self):
        SL.cmd_split("s")
        self.runs[self.probe_runs()["2"]] = ("in_progress", "", "m1", "")
        n = len(self.calls)
        self.assertEqual(SL.cmd_split("s"), 2)
        self.assertEqual(len(self.calls), n)    # no second probe while one is in flight

    def test_bisects_to_culprit_lands_prefix_labels_red(self):
        SL.cmd_split("s")                                    # probe 2
        self.finish_probe(2, "success")                      # green=2 -> probe 3
        rc = self.finish_probe(3, "failure")                 # red twice: culprit is the 3rd PR (#12)
        self.assertEqual(rc, 0)
        self.assertEqual(self.landed_subs, ["s-p2"])
        self.assertEqual([s["pr"] for s in self.states["s-p2"]["prs"]], [10, 11])
        self.assertIn(("gh", "label", "create", "ci-red", "--repo", SL.REPO, "--color", "B60205", "--description",
                       SL.RED_LABEL_DESC), self.calls)
        self.assertIn(("gh", "pr", "edit", "12", "--repo", SL.REPO, "--add-label", "ci-red"), self.calls)
        self.assertIn(("record", 12, "h2"), self.calls)
        comment = next(c for c in self.calls if c[:3] == ("gh", "pr", "comment"))
        self.assertIn("job", comment[-1])
        self.assertEqual(self.st["bisect"]["ejected"], 12)
        self.assertEqual(self.st["landed"], [10, 11])        # #13 (after the culprit) is NOT landed

    def test_first_pr_red_lands_nothing(self):
        SL.cmd_split("s")                                    # probe 2
        self.finish_probe(2, "failure")                      # red=2 -> probe 1
        self.finish_probe(1, "failure")
        self.assertEqual(self.landed_subs, [])
        self.assertEqual(self.st["bisect"]["ejected"], 10)

    def test_flaky_probe_that_is_green_on_rerun_is_not_blamed(self):
        SL.cmd_split("s")                                    # probe 2
        self.finish_probe(2, "failure", flaky=True)          # red once, green on the re-run: counts GREEN
        self.assertEqual(self.st["bisect"]["green"], 2)
        self.assertEqual(self.st["bisect"]["red"], 4)
        self.assertEqual(list(self.st["bisect"]["probes"]), ["2", "3"])

    def test_green_stack_is_not_split(self):
        self.runs[100] = ("completed", "success", "t4", "")
        with self.assertRaises(SystemExit):
            SL.cmd_split("s")

    def test_unfinished_stack_run_waits_without_probing(self):
        self.runs[100] = ("in_progress", "", "t4", "")
        self.assertEqual(SL.cmd_split("s"), 2)
        self.assertEqual([c for c in self.calls if c[0] == "dispatch"], [])

    def test_non_red_conclusion_is_refused(self):
        self.runs[100] = ("completed", "cancelled", "t4", "")
        with self.assertRaises(SystemExit):
            SL.cmd_split("s")
        self.assertEqual([c for c in self.calls if c[0] == "dispatch"], [])

    def test_red_stack_run_is_re_run_once_before_bisecting(self):
        self.st["rerun"] = False
        self.assertEqual(SL.cmd_split("s"), 2)
        self.assertEqual(self.reruns, [100])
        self.assertNotIn("bisect", self.st)
        self.assertEqual(SL.cmd_split("s"), 2)               # still red: now it is bisected, no second re-run
        self.assertEqual(self.reruns, [100])
        self.assertIn("bisect", self.st)

    def test_main_red_at_the_base_refuses_to_bisect(self):
        self.main_ok = False
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            SL.cmd_split("s")
        self.assertIn("main red at b", err.getvalue())
        self.assertEqual([c for c in self.calls if c[0] == "dispatch"], [])

    def test_no_run_at_the_base_is_refused_with_its_own_message(self):
        SL.main_ci_why = lambda sha: f"no completed ci.yml run at base {sha[:9]}"
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            SL.cmd_split("s")
        self.assertIn("refused: no completed ci.yml run at base b: fix main", err.getvalue())

    def test_partial_landing_never_ejects(self):
        self.land_only = 1                                   # only #10 of the prefix [10, 11] landed
        SL.cmd_split("s")
        self.finish_probe(2, "success")
        rc = self.finish_probe(3, "failure")
        self.assertEqual(rc, 1)
        self.assertEqual(self.st["bisect"]["landed"], [10])
        self.assertFalse(self.st["bisect"].get("ejected"))
        self.assertFalse([c for c in self.calls if c[:3] == ("gh", "pr", "edit")])
        with self.assertRaises(SystemExit):                  # a re-run must not land or eject on a moved main
            SL.cmd_split("s")
        self.assertEqual(self.landed_subs, ["s-p2"])

    def test_failed_label_leaves_the_pr_unejected_and_the_run_failing(self):
        self.fail_marker = "--add-label"
        SL.cmd_split("s")
        self.finish_probe(2, "success")
        rc = self.finish_probe(3, "failure")
        self.assertEqual(rc, 1)
        self.assertFalse(self.st["bisect"].get("ejected"))
        self.assertNotIn(("record", 12, "h2"), self.calls)

    def test_existing_label_is_not_created_again(self):
        self.fail_marker = "labelexists"
        self.assertEqual(SL.ensure_red_label(), "")
        self.assertFalse([c for c in self.calls if c[:3] == ("gh", "label", "create")])

    def test_label_create_failure_is_loud(self):
        self.fail_marker = "label create"
        self.assertIn("cannot create label", SL.ensure_red_label())

    def test_probe_branches_are_kept_with_the_recovery_path_when_the_landing_dies(self):
        self.land_only = "die"
        SL.cmd_split("s")
        self.finish_probe(2, "success")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            self.finish_probe(3, "failure")
        self.assertEqual(self.deleted, [])
        self.assertIn("KEPT scratch branches", out.getvalue())
        self.assertIn("--split s --cleanup", out.getvalue())

    def test_branches_are_kept_after_a_partial_landing_or_a_failed_eject(self):
        for marker, land_only in (("--add-label", None), (None, 1)):
            self.setUp()
            self.fail_marker, self.land_only = marker, land_only
            SL.cmd_split("s")
            self.finish_probe(2, "success")
            self.assertEqual(self.finish_probe(3, "failure"), 1)
            self.assertEqual(self.deleted, [], marker)

    def test_branches_are_deleted_once_the_split_succeeded(self):
        SL.cmd_split("s")
        self.finish_probe(2, "success")
        self.assertEqual(self.finish_probe(3, "failure"), 0)
        self.assertEqual(sorted(self.deleted), ["stack/s", "stack/s-p2", "stack/s-p3"])

    def test_a_second_split_after_a_full_landing_never_lands_again(self):
        self.fail_marker = "--add-label"
        SL.cmd_split("s")
        self.finish_probe(2, "success")
        self.assertEqual(self.finish_probe(3, "failure"), 1)     # prefix [10, 11] landed, the eject failed
        self.assertEqual(self.landed_subs, ["s-p2"])
        self.fail_marker = None
        self.assertEqual(SL.cmd_split("s"), 0)                   # the retry only ejects
        self.assertEqual(self.landed_subs, ["s-p2"])
        self.assertEqual(self.st["bisect"]["ejected"], 12)
        self.assertEqual(sorted(self.deleted), ["stack/s", "stack/s-p2", "stack/s-p3"])

    def test_delete_failure_is_reported_and_fails_the_run(self):
        self.git_rc = {"stack/s-p2": (1, "", "permission denied")}
        SL.cmd_split("s")
        self.finish_probe(2, "success")
        self.assertEqual(self.finish_probe(3, "failure"), 1)

    def test_cleanup_deletes_every_scratch_branch_and_checks_rc(self):
        SL.cmd_split("s")
        self.deleted.clear()
        self.assertEqual(SL.cmd_split_cleanup("s"), 0)
        self.assertEqual(sorted(self.deleted), ["stack/s", "stack/s-p2"])
        self.git_rc = {"stack/s": (1, "", "denied")}
        self.assertEqual(SL.cmd_split_cleanup("s"), 1)

    def test_main_ci_why_reads_the_latest_run_only(self):
        self.addCleanup(setattr, SL, "gh_api", SL.gh_api)
        SL.main_ci_why = self.saved_main_ci_why
        main_ok = lambda sha: not SL.main_ci_why(sha)       # the one main-green check, as production calls it (#217)
        for out, want in (("completed\tsuccess", True), ("completed\tfailure", False), ("", False),
                          ("in_progress\t", False)):
            SL.gh_api = lambda *a, o=out: (0, o, "")
            self.assertEqual(main_ok("abc"), want, out)
        SL.gh_api = lambda *a: (1, "", "boom")
        self.assertFalse(main_ok("abc"))

    saved_main_ci_why = staticmethod(SL.main_ci_why)

    def test_main_ci_why_distinguishes_no_run_from_a_red_run(self):
        self.addCleanup(setattr, SL, "gh_api", SL.gh_api)
        SL.main_ci_why = self.saved_main_ci_why
        none = "no completed ci.yml run at base abcdef123"
        want = {"": none, "in_progress\t": none + " (latest is in_progress)",
                "completed\tfailure": "main red at abcdef123 (latest ci.yml run: failure)", "completed\tsuccess": ""}
        for out, msg in want.items():
            SL.gh_api = lambda *a, o=out: (0, o, "")
            self.assertEqual(SL.main_ci_why("abcdef1234567"), msg, out)
        SL.gh_api = lambda *a: (1, "", "boom")
        self.assertIn("cannot read the ci.yml runs", SL.main_ci_why("abcdef1234567"))


class LandRedRoutes(Land):
    def test_red_stack_land_bisects_instead_of_landing(self):
        SL.run_info = lambda st: ("completed", "failure", "tip", "")
        seen = []
        saved = SL.cmd_split
        self.addCleanup(setattr, SL, "cmd_split", saved)
        SL.cmd_split = lambda sid: seen.append(sid) or 2
        self.assertEqual(SL.cmd_land("s1"), 2)
        self.assertEqual(seen, ["s1"])
        self.assertEqual(self.edits("--remove-label"), [])


class Ours(unittest.TestCase):
    """stack_ours / post_dispatch (#125): self-hosted routing only for owner-authored stacks, fail closed."""
    def setUp(self):
        self.calls, self.authors, self.reject_ours, self.commits = [], {}, False, {}
        saved = SL.gh_api
        self.addCleanup(setattr, SL, "gh_api", saved)
        SL.gh_api = self.gh_api

    def gh_api(self, path, *extra):
        self.calls.append((path, extra))
        if ".commits" in extra:
            return 0, str(len(self.commits.get(int(path.rsplit("/", 1)[1]), ["x"]))), ""
        if path.endswith("/commits"):
            return 0, "\n".join(self.commits.get(int(path.split("/")[-2]), ["mrveiss"])), ""
        if "/pulls/" in path:
            a = self.authors[int(path.rsplit("/", 1)[1])]
            return (1, "", "HTTP 502") if a is None else (0, a, "")
        if self.reject_ours and "inputs[ours]=true" in extra:
            return 1, "", "HTTP 422: Unexpected inputs provided: [\"ours\"]"
        return 0, "{}", ""

    def test_all_owner_is_true(self):
        self.authors = {1: "mrveiss", 2: "MrVeiss"}
        self.assertTrue(SL.stack_ours([1, 2]))

    def test_one_external_is_false(self):
        self.authors = {1: "mrveiss", 2: "someone"}
        self.assertFalse(SL.stack_ours([1, 2]))

    def test_lookup_error_is_false(self):
        self.authors = {1: "mrveiss", 2: None}
        self.assertFalse(SL.stack_ours([1, 2]))

    def test_external_or_null_commit_author_is_false(self):
        self.authors = {1: "mrveiss", 2: "mrveiss"}
        self.commits = {2: ["mrveiss", "someone"]}
        self.assertFalse(SL.stack_ours([1, 2]))
        self.commits = {2: ["mrveiss", "null"]}
        self.assertFalse(SL.stack_ours([1, 2]))
        self.commits = {2: ["mrveiss", "MrVeiss"]}
        self.assertTrue(SL.stack_ours([1, 2]))

    def test_dispatch_passes_ours(self):
        self.assertEqual(SL.post_dispatch("r", "t", "b", True)[0], 0)
        self.assertIn("inputs[ours]=true", self.calls[0][1])

    def test_422_on_ours_retries_without_it(self):
        self.reject_ours = True
        self.assertEqual(SL.post_dispatch("r", "t", "b", True)[0], 0)
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(any(a.startswith("inputs[ours]") for a in self.calls[1][1]))
