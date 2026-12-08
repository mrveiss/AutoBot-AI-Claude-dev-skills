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


class Preflight(unittest.TestCase):
    """Owner 2026-12-08 option B: per-PR gate is the pre-flight tier only; the full suite runs once, on the stack."""
    def setUp(self):
        self.rows = []
        saved = {k: getattr(SL, k) for k in ("check_rows", "_PC")}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        self.addCleanup(SL._PC.__setitem__, slice(None), list(SL._PC))
        fake = type("PC", (), {"PREFLIGHT": True, "PREFLIGHT_JOBS": ("short-check", "code-quality")})()
        SL._PC[:] = [fake]
        SL.check_rows = lambda head: self.rows

    def test_green_tier_passes(self):
        self.rows = [(1, "short-check", "completed", "success"), (2, "code-quality", "completed", "success")]
        self.assertEqual(SL.preflight_problems("h"), [])

    def test_missing_pending_and_red_are_named(self):
        self.rows = [(1, "short-check", "in_progress", ""), (2, "code-quality", "completed", "failure")]
        self.assertEqual(SL.preflight_problems("h"), ["short-check:pending", "code-quality:failure"])
        self.rows = [(2, "code-quality", "completed", "skipped")]
        self.assertEqual(SL.preflight_problems("h"), ["short-check:missing", "code-quality:missing"])

    def test_check_pr_needs_no_full_run_in_preflight_mode(self):
        self.rows = [(1, "short-check", "completed", "success"), (2, "code-quality", "completed", "success")]
        pcm = SL._PC[0]
        pcm.review_ok = lambda n, f: True
        pcm.sh_rc = lambda *a: (0, "", "")
        pcm._redis = lambda: type("R", (), {"exists": lambda self, k: 0})()
        SL.ci_run_ok = lambda head: self.fail("full ci.yml run must not be required")
        f = {"state": "OPEN", "isDraft": False, "baseRefName": "main", "mergeable": "MERGEABLE", "headRefOid": "h"}
        self.assertEqual(SL.check_pr(5, f), [])


class Split(unittest.TestCase):
    """Bisecting a red stack: probes are prefixes, strict order, the green prefix lands, the culprit is labelled."""
    def setUp(self):
        self.calls, self.runs, self.landed_subs = [], {}, []
        names = ("load", "save", "run_info", "failing_jobs", "git", "dispatch_stack", "cmd_land", "_PC")
        saved = {k: getattr(SL, k) for k in names}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        self.addCleanup(SL._PC.__setitem__, slice(None), list(SL._PC))
        self.states = {}
        self.st = {"id": "s", "base": "b", "branch": "stack/s", "run_id": 100, "landed": [], "tip": "t4",
                   "prs": [{"pr": 10 + i, "head": f"h{i}", "merge_sha": f"m{i}", "tree": f"t{i}"} for i in range(4)]}
        SL.load = lambda sid: self.states.get(sid, self.st)
        SL.save = lambda st: self.states.__setitem__(st["id"], st)
        SL.run_info = lambda st: self.runs[st["run_id"]]
        SL.failing_jobs = lambda rid: [f"job{rid}"]
        SL.git = lambda *a, **k: (self.calls.append(("git",) + a), (0, "", ""))[1]
        SL.dispatch_stack = self.dispatch
        SL.cmd_land = self.cmd_land
        SL._PC[:] = [type("PC", (), {"sh_rc": lambda s, *a: (self.calls.append(a), (0, "", ""))[1]})()]
        self.runs[100] = ("completed", "failure", "t4", "")

    def dispatch(self, sid, tip, base, branch=None):
        self.calls.append(("dispatch", branch))
        return 200 + len(self.calls)

    def cmd_land(self, sid):
        self.landed_subs.append(sid)
        self.states[sid]["landed"] = [s["pr"] for s in self.states[sid]["prs"]]
        return 0

    def probe_runs(self):
        return {m: p["run_id"] for m, p in self.st["bisect"]["probes"].items()}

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
        self.runs[self.probe_runs()["2"]] = ("completed", "success", "m1", "")
        SL.cmd_split("s")                                    # green=2 -> probe 3
        self.runs[self.probe_runs()["3"]] = ("completed", "failure", "m2", "")
        rc = SL.cmd_split("s")                               # red=3: culprit is the 3rd PR (#12)
        self.assertEqual(rc, 0)
        self.assertEqual(self.landed_subs, ["s-p2"])
        self.assertEqual([s["pr"] for s in self.states["s-p2"]["prs"]], [10, 11])
        self.assertIn(("gh", "pr", "edit", "12", "--repo", SL.REPO, "--add-label", "ci-red"), self.calls)
        comment = next(c for c in self.calls if c[:3] == ("gh", "pr", "comment"))
        self.assertIn("job", comment[-1])
        self.assertEqual(self.st["bisect"]["ejected"], 12)
        self.assertEqual(self.st["landed"], [10, 11])        # #13 (after the culprit) is NOT landed

    def test_first_pr_red_lands_nothing(self):
        SL.cmd_split("s")                                    # probe 2
        self.runs[self.probe_runs()["2"]] = ("completed", "failure", "m1", "")
        SL.cmd_split("s")                                    # red=2 -> probe 1
        self.runs[self.probe_runs()["1"]] = ("completed", "failure", "m0", "")
        SL.cmd_split("s")
        self.assertEqual(self.landed_subs, [])
        self.assertEqual(self.st["bisect"]["ejected"], 10)

    def test_green_stack_is_not_split(self):
        self.runs[100] = ("completed", "success", "t4", "")
        with self.assertRaises(SystemExit):
            SL.cmd_split("s")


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
