"""Owner 2026-12-09 "CI only for PRs landing on main and nowhere else": stack runs only, no per-PR CI."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, os, subprocess, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


PC = load("pc_stack_only", "pr-coordinator")
SL = load("sl_stack_only", "stack-land")
GREEN = [(1, "No commit trailers", "completed", "success"),
         (2, "No open blocks-merge issues reference this PR", "completed", "success")]
FACTS = {"state": "OPEN", "isDraft": False, "baseRefName": "main", "mergeable": "MERGEABLE", "headRefOid": "h" * 40,
         "headRefName": "br", "labels": [{"name": "land-next"}]}


class CoordinatorSwitch(unittest.TestCase):
    def test_default_is_off(self):
        self.assertFalse(PC.PER_PR_CI)

    def test_env_one_turns_it_on(self):
        with mock.patch.dict(os.environ, {"PR_COORDINATOR_PER_PR_CI": "1"}):
            self.assertTrue(load("pc_on", "pr-coordinator").PER_PR_CI)

    def test_dispatch_ci_posts_nothing_and_owns_ci(self):
        with mock.patch.object(PC, "sh") as sh, mock.patch.object(PC, "dispatch_workflow") as dw:
            self.assertTrue(PC.dispatch_ci(7, {"headRefOid": "a" * 40}, {}, [], []))
        sh.assert_not_called(); dw.assert_not_called()

    def test_slot_ci_phase_starts_nothing_and_continues_to_the_stack(self):
        with mock.patch.object(PC, "dispatch_ci") as d, mock.patch.object(PC, "start_ci_or_report") as s, \
                mock.patch.object(PC, "sh") as sh:
            self.assertFalse(PC.slot_ci_phase(7, {"headRefOid": "a" * 40}, False, {}, [], []))
        d.assert_not_called(); s.assert_not_called(); sh.assert_not_called()

    def test_landing_priority_yields_no_preflights(self):
        with mock.patch.object(PC, "landing_tiers"), mock.patch.object(PC, "yield_queued_preflights") as y:
            PC.landing_priority_phase([], {}, [])
        y.assert_not_called()

    def test_preflight_admission_refuses_with_the_rule(self):
        why = PC.preflight_refusal(7, {"isDraft": False}, mock.Mock(), {})
        self.assertIn("owner 2026-12-09", why)

    def test_slot_pr_is_ready_for_stack_never_safe_merged(self):
        with mock.patch.object(PC, "ready_for_stack") as rfs, mock.patch.object(PC, "slot_land_phase") as lp, \
                mock.patch.object(PC, "slot_ci_phase", return_value=False), \
                mock.patch.object(PC, "_land_wait", return_value=False), \
                mock.patch.object(PC, "proof_blocked", return_value=False), \
                mock.patch.object(PC, "review_gate_blocked", return_value=False), \
                mock.patch.object(PC, "preboard_advisory"):
            PC._land_slot_full(7, {"awaiting": False, "headRefOid": "a" * 40}, [], set(), mock.Mock(), {}, [], [])
        rfs.assert_called_once(); lp.assert_not_called()


class PreflightDispatchScript(unittest.TestCase):
    def run_it(self, **env):
        e = {k: v for k, v in os.environ.items() if k != "PREFLIGHT_DISPATCH_OVERRIDE"} | env
        return subprocess.run([str(SCRIPTS / "preflight-dispatch"), "7"], env=e, capture_output=True, text=True)

    def test_refuses_citing_the_owner_rule(self):
        r = self.run_it()
        self.assertEqual(r.returncode, 2)
        self.assertIn("owner rule 2026-12-09", r.stderr)
        self.assertIn("PREFLIGHT_DISPATCH_OVERRIDE=1", r.stderr)


class StackAdmission(unittest.TestCase):
    def setUp(self):
        for k in ("check_rows", "metadata_problems"):
            self.addCleanup(setattr, SL, k, getattr(SL, k))
        self.addCleanup(SL._PC.__setitem__, slice(None), list(SL._PC))
        pcm = load("pc_adm", "pr-coordinator")
        pcm.review_ok = lambda n, f: self.signed
        pcm.sh_rc = lambda *a, **kw: (self.proof_rc, "", "")
        pcm._redis = lambda: type("R", (), {"exists": lambda s, k: self.held})()
        SL._PC[:] = [pcm]
        self.signed, self.proof_rc, self.held, self.rows = True, 0, False, []
        SL.check_rows = lambda head: self.rows

    def test_admitted_without_any_preflight_result(self):
        SL.preflight_problems = lambda h: self.fail("pre-flight results are not read")
        self.assertEqual(SL.check_pr(7, dict(FACTS)), [])

    def test_unsigned_held_conflicting_draft_and_proof_fail_still_stop(self):
        self.signed = False
        self.assertIn("no ledger approve", " ".join(SL.check_pr(7, dict(FACTS))))
        self.signed, self.held = True, True
        self.assertIn("ledger hold", " ".join(SL.check_pr(7, dict(FACTS))))
        self.held, self.proof_rc = False, 1
        self.assertIn("proof-check", " ".join(SL.check_pr(7, dict(FACTS))))
        self.proof_rc = 0
        self.assertIn("mergeable=CONFLICTING", " ".join(SL.check_pr(7, {**FACTS, "mergeable": "CONFLICTING"})))
        self.assertIn("non-draft", " ".join(SL.check_pr(7, {**FACTS, "isDraft": True})))

    def test_land_requires_the_metadata_contexts_plan_does_not(self):
        self.assertEqual(SL.check_pr(7, dict(FACTS)), [])                       # --plan: nothing run yet
        self.assertIn("metadata checks at head: No commit trailers:missing",
                      " ".join(SL.check_pr(7, dict(FACTS), metadata=True)))   # --land
        self.rows = GREEN
        self.assertEqual(SL.check_pr(7, dict(FACTS), metadata=True), [])
        self.rows = [(3, GREEN[0][1], "completed", "failure")]
        self.assertIn("failure", " ".join(SL.check_pr(7, dict(FACTS), metadata=True)))

    def test_the_findings_context_is_read_only_by_the_land_time_gate_never_by_check_pr(self):
        """#258: one findings verdict per land, the fresh run of `--findings-gate`; its context is never read here."""
        self.rows = [GREEN[0]]                          # no findings check-run at all: still no problem from check_pr
        self.assertEqual(SL.check_pr(7, dict(FACTS), metadata=True), [])
        self.rows = [GREEN[0], (3, GREEN[1][1], "completed", "failure")]
        self.assertEqual(SL.check_pr(7, dict(FACTS), metadata=True), [])
        self.assertNotIn(SL.FINDINGS_CONTEXT, SL.metadata_contexts())
        self.assertEqual(SL.metadata_contexts(), ("No commit trailers",))


class BuildMetadata(unittest.TestCase):
    def setUp(self):
        self.calls = []
        for k in ("pr_facts", "gh_api"):
            self.addCleanup(setattr, SL, k, getattr(SL, k))
        self.addCleanup(SL._PC.__setitem__, slice(None), list(SL._PC))
        SL._PC[:] = [type("PC", (), {"sh_rc": lambda s, *a, **kw: self.calls.append(a) or (0, "", "")})()]
        self.facts = dict(FACTS, labels=[])
        SL.pr_facts = lambda n: self.facts
        SL.gh_api = lambda path, *x: self.calls.append((path,) + x) or (0, "basesha", "")

    def test_ensures_land_next_then_dispatches_the_metadata_workflow_at_the_head(self):
        self.assertEqual(SL.dispatch_metadata([(7, "h" * 40)], False), [])
        flat = [" ".join(c) for c in self.calls]
        self.assertTrue(any("--add-label land-next" in c for c in flat))
        for wf in SL.METADATA_WORKFLOWS:
            c = next(c for c in flat if f"{wf}/dispatches" in c)
            self.assertIn("ref=br", c); self.assertIn("inputs[pr_number]=7", c)
            self.assertIn("inputs[head_sha]=" + "h" * 40, c); self.assertIn("inputs[base_sha]=basesha", c)
        self.assertFalse(any("pr-blocking-findings" in c for c in flat))     # #258: dispatched once, at --land

    def test_labelled_pr_is_not_relabelled_and_dry_run_posts_nothing(self):
        self.facts = dict(FACTS)
        SL.dispatch_metadata([(7, "h" * 40)], False)
        self.assertFalse(any("--add-label" in " ".join(c) for c in self.calls))
        self.calls.clear()
        SL.dispatch_metadata([(7, "h" * 40)], True)
        self.assertEqual(self.calls, [])

    def test_approved_fork_dispatches_at_the_mirror_ref_via_pr_coordinators_mirror(self):
        """#299: the approved fork head is mirrored by pr-coordinator's own mirror_fork_head (not a copy)."""
        mirrored = []
        def mirror(s, n, p, seen, log, att):
            mirrored.append((n, p["headRefOid"]))
            return f"ci/pr-{n}"
        SL._PC[:] = [type("PC", (), {"sh_rc": lambda s, *a, **kw: (0, "", ""), "MIRROR_PREFIX": "ci/pr-",
                                     "fork_approved": lambda s, n, h: h == "h" * 40, "mirror_fork_head": mirror})()]
        self.facts = dict(FACTS, isCrossRepository=True, labels=[])
        self.assertEqual(SL.dispatch_metadata([(7, "h" * 40)], False), [])
        self.assertEqual(mirrored, [(7, "h" * 40)])
        flat = [" ".join(c) for c in self.calls]
        for wf in SL.METADATA_WORKFLOWS:
            self.assertIn("ref=ci/pr-7", next(c for c in flat if f"{wf}/dispatches" in c))
        self.assertTrue(SL.dispatch_metadata([(7, "m" * 40)], False))          # head moved: approval void, no mirror
        self.assertEqual(mirrored, [(7, "h" * 40)])

    def test_end_of_stack_cleans_only_its_fork_members_mirrors(self):
        got = []
        SL._PC[:] = [type("PC", (), {"mirror_cleanup": lambda s, prs, slots, log, seen=None, only=None: got.append(only)})()]
        self.facts = dict(FACTS, isCrossRepository=True)
        SL.mirror_cleanup_members({"prs": [{"pr": 7}]})
        self.assertEqual(got, [{7}])

    def test_fork_head_and_failed_dispatch_are_reported(self):
        self.facts = dict(FACTS, isCrossRepository=True)
        SL._PC[:] = [type("PC", (), {"sh_rc": lambda s, *a, **kw: (0, "", ""), "fork_approved": lambda s, n, h: False})()]
        self.assertIn("fork head", SL.dispatch_metadata([(7, "h" * 40)], False)[0])
        self.assertFalse(any("dispatches" in " ".join(c) for c in self.calls))
        self.facts = dict(FACTS)
        SL.gh_api = lambda path, *x: (1, "", "boom")
        self.assertTrue(SL.dispatch_metadata([(7, "h" * 40)], False))
