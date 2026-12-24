"""#275: the landing loop's tick decisions (land / retry / done), the fill, the Dependabot order, the retire helper and
the ledger tunnel. Every process is faked; the tunnel test runs the real script against a fake ssh."""
import _sandbox  # noqa: F401
import importlib.machinery, importlib.util, json, os, stat, subprocess, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


LOOP = load("landing_loop_t", "landing-loop")
RETIRE = load("stack_retire_t", "stack-retire")
SL = load("stack_land_for_loop", "stack-land")
HINT = "run: stack-land --land {sid} --without 7,9"


class FakeOps:
    def __init__(self):
        self.land_results, self.partial_results, self.states, self.build_results = {}, {}, {}, []
        self.calls, self.prs, self.pr_states, self.retired = [], [], {}, []
        self.retire_ok = True
        self.failed = {}
        self.without_result = (0, "LANDED: [1]")

    def failed_jobs(self, run):
        jobs = self.failed.get(run, [])
        return jobs if jobs is None else [j if isinstance(j, tuple) else (j, "failure") for j in jobs]

    def run_state(self, run):
        return self.states.get(run, "in_progress null")

    def stack_land(self, args):
        self.calls.append(tuple(args))
        key = args[1]
        table = self.partial_results if "--partial" in args else self.land_results
        if "--without" in args:
            return self.without_result
        return table[key]

    def build_log(self, name):
        return Path("/nonexistent") / name

    def build(self, args, name):
        self.calls.append(("--build", *args))
        return self.build_results.pop(0)

    def open_prs(self):
        return self.prs

    def pr_state(self, n):
        return self.pr_states.get(n, "OPEN")

    def retire(self, sid, reason):
        self.retired.append((sid, reason))
        return self.retire_ok


class LoopBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.cfg = LOOP.Config({"STACK_LAND_STATE": str(self.state), "LANDING_LOOP_CHECKOUT": self.tmp.name,
                                "LANDING_LOOP_REPO": "o/r",
                                "LANDING_LOOP_ORDER_FILE": str(self.state / "order.json")})
        (self.state / "order.json").write_text("[]", encoding="utf-8")
        self.ops, self.events = FakeOps(), []
        self.loop = LOOP.Loop(self.cfg, self.ops, self.events.append)

    def stack(self, sid, run=11, **extra):
        (self.state / f"{sid}.json").write_text(json.dumps({"id": sid, "run_id": run, "prs": [], **extra}),
                                                encoding="utf-8")

    def done(self, sid):
        return (self.state / f".done-{sid}").exists()


class GreenStack(LoopBase):
    def land(self, rc, text="", sid="20261221-1000"):
        self.stack(sid)
        self.ops.states[11] = "completed success"
        self.ops.land_results[sid] = (rc, text)
        self.loop.tick()
        return sid

    def test_a_landed_stack_is_done(self):
        sid = self.land(0, "LANDED: [1, 2]  NOT landed: []")
        self.assertTrue(self.done(sid))
        self.assertIn("EVENT landed", self.events[0])

    def test_an_infra_refusal_with_an_empty_reason_is_retried_not_done(self):
        """The 2026-12-21 stall: the ledger was unreachable, the refusal text was empty, the done marker was written."""
        sid = self.land(LOOP.RC_INFRA, "")
        self.assertFalse(self.done(sid))
        self.assertEqual(self.loop.inflight, 1)
        self.assertIn("EVENT pending", self.events[0])

    def test_a_pending_satellite_is_retried_not_done(self):
        sid = self.land(LOOP.RC_SATELLITE_PENDING, "pending by gate satellite")
        self.assertFalse(self.done(sid))
        self.assertEqual(self.loop.inflight, 1)

    def test_a_refusal_about_the_stack_is_done_whatever_its_text(self):
        sid = self.land(1, "refused by gate pr-checks: #3 pending\nstack lock held by another")
        self.assertTrue(self.done(sid))
        self.assertEqual(self.loop.inflight, 0)

    def test_main_moved_retires_the_stack_so_its_members_are_rebuilt(self):
        sid = self.land(1, "refused by gate main-moved: main is not at the stack base")
        self.assertEqual(self.ops.retired, [(sid, "main moved under the green stack: rebuild")])
        self.assertTrue(self.done(sid))

    def test_a_failed_retire_is_named_not_reported_as_retired(self):
        self.ops.retire_ok = False
        self.land(1, "refused by gate main-moved: x")
        self.assertTrue(any("retire-failed" in e for e in self.events))
        self.assertFalse(any("EVENT retired" in e for e in self.events))

    def test_a_failed_retire_leaves_the_stack_unmarked_so_it_is_retried(self):
        self.ops.retire_ok = False
        sid = self.land(1, "refused by gate main-moved: x")
        self.assertFalse(self.done(sid))
        self.assertEqual(self.loop.inflight, 1)

    def test_a_crash_in_one_stack_is_named_and_the_others_still_run(self):
        (self.state / "20261221-0900.json").write_text("{not json", encoding="utf-8")
        sid = self.land(0, "LANDED: [1]")
        self.assertTrue(self.done(sid))
        self.assertTrue(any("step-error 20261221-0900" in e for e in self.events))

    def test_consecutive_infra_refusals_escalate_at_the_cap_and_free_the_fill(self):
        self.cfg.infra_cap = 3
        sid = "20261221-1000"
        for _ in range(2):
            self.land(LOOP.RC_INFRA, "unknown refusal text", sid)
            self.assertEqual(self.loop.inflight, 1)
        self.land(LOOP.RC_INFRA, "unknown refusal text", sid)
        self.assertEqual(self.loop.inflight, 0)
        self.assertTrue(any("EVENT escalate" in e and "3 consecutive" in e for e in self.events))
        self.assertFalse(self.done(sid))

    def test_a_satellite_without_a_verdict_escalates_at_the_cap_and_frees_the_fill(self):
        self.cfg.infra_cap = 3
        sid = "20261221-1000"
        for _ in range(2):
            self.land(LOOP.RC_SATELLITE_HELD, "pending by gate satellites: no verdict", sid)
            self.assertEqual(self.loop.inflight, 1)
        self.land(LOOP.RC_SATELLITE_HELD, "pending by gate satellites: no verdict", sid)
        self.assertEqual(self.loop.inflight, 0)
        self.assertTrue(any("EVENT escalate" in e and "3 consecutive holds without a satellite verdict" in e
                            for e in self.events))
        self.assertFalse(self.done(sid))
        self.assertEqual(SL.SATELLITE_HELD_RC, LOOP.RC_SATELLITE_HELD)

    def test_a_partial_land_held_without_a_verdict_is_retried_not_red(self):
        self.assertEqual(LOOP.partial_decision(LOOP.RC_SATELLITE_HELD), "retry")

    def test_a_non_infra_result_resets_the_streak(self):
        self.cfg.infra_cap = 3
        sid = "20261221-1000"
        self.land(LOOP.RC_INFRA, "x", sid)
        self.land(LOOP.RC_SATELLITE_PENDING, "x", sid)
        self.assertFalse((self.state / f".infra-{sid}").exists())

    def test_a_retried_without_result_is_never_done_and_counted_ones_escalate_at_the_cap(self):
        self.cfg.infra_cap = 3
        cases = ((LOOP.RC_SATELLITE_HELD, "20261221-1000"), (LOOP.RC_INFRA, "20261221-1001"),
                 (LOOP.RC_SATELLITE_PENDING, "20261221-1002"))
        for rc, sid in cases:
            with self.subTest(rc=rc):
                self.events.clear()
                self.ops.without_result = (rc, "pending by gate satellites: no verdict")
                for _ in range(3):
                    self.land(1, HINT.format(sid=sid), sid)
                    self.assertFalse(self.done(sid))
                escalated = [e for e in self.events if e.startswith(f"EVENT escalate {sid}: 3 consecutive")]
                self.assertEqual(len(escalated), 0 if rc == LOOP.RC_SATELLITE_PENDING else 1)
                self.assertEqual(self.loop.inflight, 1 if rc == LOOP.RC_SATELLITE_PENDING else 0)
                self.stack(sid, retired="test")     # out of the way of the next case
        self.ops.without_result = (0, "LANDED: [1]")
        sid = "20261221-1003"
        self.land(1, HINT.format(sid=sid), sid)
        self.assertTrue(self.done(sid))

    def test_the_without_hint_lands_the_rest(self):
        sid = "20261221-1100"
        self.land(1, "refused by gate findings-gate: #7\n" + HINT.format(sid=sid), sid)
        self.assertIn(("--land", sid, "--without", "7,9"), self.ops.calls)
        self.assertTrue(self.done(sid))


class QuotaBackoff(LoopBase):
    """#123: a run refused for GitHub quota pauses every phase for LANDING_LOOP_QUOTA_BACKOFF (default 15 min)."""
    QUOTA = "GitHub core rate limit exceeded; resets 10:00 (in 600s)"

    def setUp(self):
        super().setUp()
        self.now = 1000.0
        self.loop = LOOP.Loop(self.cfg, self.ops, self.events.append, clock=lambda: self.now)

    def refuse(self, rc=LOOP.RC_INFRA, text=QUOTA, sid="20261221-1000"):
        self.stack(sid)
        self.ops.states[11] = "completed success"
        self.ops.land_results[sid] = (rc, text)
        self.loop.once()
        self.ops.calls.clear()
        self.events.clear()

    def test_the_default_is_fifteen_minutes_and_env_backed(self):
        self.assertEqual(self.cfg.quota_backoff, 900)
        cfg = LOOP.Config({"STACK_LAND_STATE": "/s", "LANDING_LOOP_REPO": "o/r", "LANDING_LOOP_QUOTA_BACKOFF": "30"})
        self.assertEqual(cfg.quota_backoff, 30)

    def test_a_quota_refusal_pauses_every_phase_until_the_backoff_ends(self):
        self.refuse()
        self.now += 599
        self.assertEqual(self.loop.once(), 0)
        self.assertEqual(self.ops.calls, [])
        self.assertIn("EVENT quota-backoff", self.events[0])

    def test_the_loop_resumes_after_the_backoff(self):
        self.refuse()
        self.now += 601
        self.ops.land_results["20261221-1000"] = (0, "LANDED: [1]")
        self.ops.build_results = [(1, "SKIPPED")]
        self.loop.once()
        self.assertIn(("--land", "20261221-1000"), self.ops.calls)

    def test_an_infra_refusal_without_the_quota_text_does_not_back_off(self):
        self.refuse(text="stack lock held by another build/land/split")
        self.assertEqual(self.loop.quota_until, 0.0)

    def test_a_non_infra_exit_with_the_quota_text_does_not_back_off(self):
        self.refuse(rc=1, text=self.QUOTA)
        self.assertEqual(self.loop.quota_until, 0.0)

    def test_a_refusal_inside_tick_stops_the_same_passes_fill_and_dependabot_fill(self):
        self.cfg.dep_order = ["7"]
        self.ops.prs = [{"number": 5, "isDraft": False, "author": {"login": "a"}, "mergeable": "MERGEABLE"}]
        self.refuse_once()
        self.assertFalse(any(c[0] == "--build" for c in self.ops.calls))

    def refuse_once(self):
        self.stack("20261221-1000")
        self.ops.states[11] = "completed success"
        self.ops.land_results["20261221-1000"] = (LOOP.RC_INFRA, self.QUOTA)
        self.loop.once()

    def test_a_reset_time_shorter_than_the_backoff_wins(self):
        self.refuse_once()
        self.assertEqual(self.loop.quota_until, 1000.0 + 600)

    def test_a_reset_time_longer_than_the_backoff_is_capped(self):
        self.refuse(text="GitHub core rate limit exceeded; resets 10:00 (in 5000s)")
        self.assertEqual(self.loop.quota_until, 1000.0 + 900)

    def test_a_quota_refused_build_starts_the_backoff(self):
        self.ops.prs = [{"number": 5, "isDraft": False, "author": {"login": "a"}, "mergeable": "MERGEABLE"}]
        self.ops.build_results = [(LOOP.RC_INFRA, self.QUOTA)]
        self.loop.fill()
        self.assertEqual(self.loop.quota_until, 1000.0 + 600)       # the reset time in the text is shorter


class HostSetupVerdict(LoopBase):
    """#281: a build refused for a host-only reason escalates once and is probed, not retried every tick."""
    NO_RT = "PRECHECK FAILED (sidepiece setup): no-container-runtime"

    def setUp(self):
        super().setUp()
        self.now = 1000.0
        self.loop = LOOP.Loop(self.cfg, self.ops, self.events.append, clock=lambda: self.now)
        self.ops.prs = [{"number": 5, "isDraft": False, "author": {"login": "a"}, "mergeable": "MERGEABLE"}]

    def builds(self):
        return sum(c[0] == "--build" for c in self.ops.calls)

    def test_one_escalate_then_no_further_build_inside_the_retry_window(self):
        self.ops.build_results = [(3, self.NO_RT)]
        for _ in range(3):
            self.loop.fill()
        self.assertEqual(sum("EVENT escalate" in e for e in self.events), 1)
        self.assertIn("no-container-runtime", self.events[0])
        self.assertFalse(any("build-failed" in e for e in self.events))
        self.assertEqual(self.builds(), 1)

    def test_one_probe_after_the_retry_window_escalates_no_second_time(self):
        self.assertEqual(self.cfg.setup_retry, 3600)
        self.ops.build_results = [(3, self.NO_RT), (3, self.NO_RT)]
        self.loop.fill()
        self.now += 3601
        self.loop.fill()
        self.loop.fill()
        self.assertEqual(self.builds(), 2)
        self.assertEqual(sum("EVENT escalate" in e for e in self.events), 1)

    def test_a_successful_probe_clears_the_block(self):
        self.ops.build_results = [(3, self.NO_RT), (0, "dispatched; run 9"), (0, "dispatched; run 10")]
        self.loop.fill()
        self.now += 3601
        self.loop.fill()
        self.assertEqual(self.loop.setup_blocked, {})
        self.loop.fill()
        self.assertEqual(self.builds(), 3)

    def test_a_probe_passing_setup_and_failing_the_guards_clears_the_block(self):
        self.ops.build_results = [(3, self.NO_RT), (3, "PRECHECK FAILED (guards)\nguard x failed"), (0, "dispatched; run 10")]
        self.loop.fill()
        self.now += 3601
        self.loop.fill()
        self.assertEqual(self.loop.setup_blocked, {})
        self.assertTrue(any("build-failed" in e for e in self.events))
        self.loop.fill()
        self.assertEqual(self.builds(), 3)

    def test_later_stage_verdicts_are_exactly_guards_short_check_and_repo_tests(self):
        """`--paths` is printed only by stack-land's --precheck-only (cmd_precheck_only); the loop never builds with it (#293)."""
        for out in ("PRECHECK FAILED", "PRECHECK FAILED (guards)", "PRECHECK FAILED (short-check)", "PRECHECK INFRA (guards)"):
            self.assertTrue(LOOP.LATER_STAGE_RE.search(out), out)
        for out in ("PRECHECK FAILED (--paths)", "PRECHECK FAILED (sidepiece setup): x"):
            self.assertIsNone(LOOP.LATER_STAGE_RE.search(out), out)
        self.assertNotIn("--paths", LOOP.LATER_STAGE_RE.pattern)

    def test_verdicts_that_print_before_or_without_setup_do_not_clear_the_block(self):
        for out in ("PRECHECK FAILED (setup): --paths x", "PRECHECK FAILED (sidepiece setup): python-floor-3.12",
                    "PRECHECK ABORTED at #5: merge conflict; members without a verdict: [5]"):
            self.loop.setup_blocked = {"no-container-runtime": 1000.0}
            self.loop.report_build("built", "build-failed", 3, out, "")
            self.assertEqual(list(self.loop.setup_blocked), ["no-container-runtime"], out)

    def test_a_real_setup_failure_still_holds_and_escalates_once(self):
        self.ops.build_results = [(3, self.NO_RT), (3, self.NO_RT)]
        self.loop.fill()
        self.loop.fill()
        self.assertEqual(list(self.loop.setup_blocked), ["no-container-runtime"])
        self.now += 3601
        self.loop.fill()
        self.loop.fill()
        self.assertEqual(self.builds(), 2)
        self.assertEqual(sum("EVENT escalate" in e for e in self.events), 1)

    def test_the_dependabot_fill_is_also_held(self):
        self.cfg.dep_order = ["7"]
        self.ops.build_results = [(3, self.NO_RT)]
        self.loop.fill()
        self.loop.dep_fill()
        self.assertEqual(self.builds(), 1)

    def test_tick_still_lands_a_green_stack_while_setup_blocked(self):
        self.ops.build_results = [(3, self.NO_RT)]
        self.loop.fill()
        self.stack("20261221-1000")
        self.ops.states[11] = "completed success"
        self.ops.land_results["20261221-1000"] = (0, "LANDED: [1]")
        self.loop.tick()
        self.assertIn(("--land", "20261221-1000"), self.ops.calls)
        self.assertTrue(self.done("20261221-1000"))

    def test_only_host_reasons_block_the_tree_derived_ones_are_build_failures(self):
        for why in ("no-container-runtime", "flock-missing", "python3-missing"):
            self.assertEqual(LOOP.host_setup_reasons(f"PRECHECK FAILED (sidepiece setup): {why}"), [why])
        for why in ("python-floor-unparsable", "python-floor-missing", "requirements-unreadable", "fetch failed",
                    "mirror clone failed", "venv build failed", "service-unhealthy db"):
            self.assertEqual(LOOP.host_setup_reasons(f"PRECHECK FAILED (sidepiece setup): {why}"), [], why)
        self.ops.build_results = [(3, "PRECHECK FAILED (sidepiece setup): python-floor-unparsable")]
        self.loop.fill()
        self.assertIn("build-failed", self.events[0])
        self.assertEqual(self.loop.setup_blocked, {})

    def test_a_multi_reason_verdict_blocks_on_its_host_reason_only(self):
        self.ops.build_results = [(3, "PRECHECK FAILED (sidepiece setup): no-container-runtime; fetch failed")]
        self.loop.fill()
        self.assertEqual(list(self.loop.setup_blocked), ["no-container-runtime"])
        self.assertEqual(sum("EVENT escalate" in e for e in self.events), 1)
        self.assertFalse(any("build-failed" in e for e in self.events))


class OtherStacks(LoopBase):
    def test_a_red_stack_is_partial_landed_and_done(self):
        self.stack("20261221-1200")
        self.ops.states[11] = "completed failure"
        self.ops.partial_results["20261221-1200"] = (1, "refused: every member is a culprit")
        self.loop.tick()
        self.assertTrue(self.done("20261221-1200"))
        self.assertEqual(self.ops.calls, [("--land", "20261221-1200", "--partial")])

    def test_a_red_stack_with_an_infra_refusal_is_retried(self):
        self.stack("20261221-1200")
        self.ops.states[11] = "completed failure"
        self.ops.partial_results["20261221-1200"] = (LOOP.RC_INFRA, "")
        self.loop.tick()
        self.assertFalse(self.done("20261221-1200"))
        self.assertEqual(self.loop.inflight, 1)

    def test_partial_rerun_code_rechecks_later(self):
        self.stack("20261221-1200")
        self.ops.states[11] = "completed failure"
        self.ops.partial_results["20261221-1200"] = (2, "")
        self.loop.tick()
        self.assertFalse(self.done("20261221-1200"))

    def test_running_unreadable_retired_and_done_stacks(self):
        self.stack("20261221-1300", run=21)                      # running
        self.stack("20261221-1301", run=22)                      # GitHub unreadable
        self.ops.run_state = lambda run: None if run == 22 else "in_progress null"
        self.stack("20261221-1302", run=23, retired={"reason": "x"})
        self.stack("20261221-1303", run=24)
        (self.state / ".done-20261221-1303").touch()
        self.loop.tick()
        self.assertEqual(self.loop.inflight, 2)
        self.assertTrue(self.done("20261221-1302"))
        self.assertEqual(self.ops.calls, [])

    def test_stacks_before_since_are_ignored(self):
        self.cfg.since = "20261221-1400"
        self.stack("20261221-1359")
        self.ops.states[11] = "completed success"
        self.loop.tick()
        self.assertEqual(self.ops.calls, [])


class Fill(LoopBase):
    PRS = [{"number": 5, "isDraft": False, "author": {"login": "a"}, "mergeable": "MERGEABLE"},
           {"number": 3, "isDraft": False, "author": {"login": "a"}, "mergeable": "MERGEABLE"},
           {"number": 4, "isDraft": True, "author": {"login": "a"}, "mergeable": "MERGEABLE"},
           {"number": 6, "isDraft": False, "author": {"login": "app/dependabot"}, "mergeable": "MERGEABLE"},
           {"number": 8, "isDraft": False, "author": {"login": "a"}, "mergeable": "CONFLICTING"},
           {"number": 99, "isDraft": False, "author": {"login": "a"}, "mergeable": "MERGEABLE"}]

    def test_candidates_skip_draft_dependabot_conflicting_and_excluded(self):
        import re
        self.assertEqual(LOOP.select_candidates(self.PRS, re.compile(r"^99$")), [3, 5])

    def test_fill_builds_in_order_and_reports_the_dispatch(self):
        self.ops.prs = self.PRS[:2]
        self.ops.build_results = [(0, "stack 20261221-1500 dispatched; run 5")]
        self.loop.fill()
        self.assertEqual(self.ops.calls, [("--build", "--precheck-targeted", "3", "5")])
        self.assertIn("EVENT built", self.events[0])

    def test_fill_stops_at_the_inflight_cap(self):
        self.loop.inflight = 2
        self.loop.fill()
        self.assertEqual(self.ops.calls, [])

    def test_an_infra_build_refusal_is_deferred_by_name_and_a_verdict_is_reported(self):
        self.ops.prs = self.PRS[:1]
        self.ops.build_results = [(LOOP.RC_INFRA, "stack lock held by another build/land/split")]
        self.loop.fill()
        self.assertEqual(len(self.events), 1)
        self.assertIn("EVENT build-deferred rc=76", self.events[0])
        self.assertIn("stack lock held", self.events[0])
        self.events.clear()
        self.ops.build_results = [(1, "SKIPPED #5: not mergeable")]
        self.loop.fill()
        self.assertIn("build-failed", self.events[0])

    def test_a_timed_out_precheck_build_is_build_deferred_not_build_failed(self):
        """#291: stack-land exits 76 for an all-timeout build; report_build must say build-deferred."""
        self.loop.report_build("built", "build-failed", LOOP.RC_INFRA,
                               "build deferred: the targeted pre-check was inconclusive (timed out) for #7", "")
        self.assertEqual(len(self.events), 1)
        self.assertIn("EVENT build-deferred rc=76", self.events[0])
        self.assertNotIn("build-failed", self.events[0])

    def test_a_pr_that_always_times_out_escalates_by_name_and_consecutive_deferrals_escalate(self):
        self.cfg.infra_cap = 2
        out = "ESCALATE #7: its targeted pre-check timed out 5 builds in a row\nbuild deferred: x"
        self.loop.report_build("built", "build-failed", LOOP.RC_INFRA, out, "")
        self.assertTrue(any("EVENT escalate build" in e and "#7" in e for e in self.events))
        self.events.clear()
        self.loop.report_build("built", "build-failed", LOOP.RC_INFRA, "build deferred: x", "")
        self.assertTrue(any("2 consecutive deferred builds" in e for e in self.events))
        self.events.clear()
        self.loop.report_build("built", "build-failed", 1, "refused", "")      # any other result resets the streak
        self.assertFalse((self.state / ".infra-build").exists())

    def test_a_pr_with_no_author_is_a_candidate_not_a_crash(self):
        self.assertEqual(LOOP.select_candidates([{"number": 1, "isDraft": False, "author": None}], None), [1])

    def test_no_candidates_is_idle(self):
        self.loop.fill()
        self.assertEqual(self.events, ["EVENT idle: no candidates"])


class BuildPolling(LoopBase):
    """#289: a long-running build never delays landing a stack whose run already finished."""
    def setUp(self):
        super().setUp()
        self.cfg = LOOP.Config({"STACK_LAND_STATE": str(self.state), "LANDING_LOOP_CHECKOUT": self.tmp.name,
                                "LANDING_LOOP_REPO": "o/r", "LANDING_LOOP_SLEEP": "0.01"})
        self.ops = SlowBuildOps()
        self.loop = LOOP.Loop(self.cfg, self.ops, self.events.append)
        self.ops.prs = [{"number": 5, "isDraft": False, "author": {"login": "a"}, "mergeable": "MERGEABLE"}]

    def test_a_finished_red_run_is_partial_landed_before_the_build_returns(self):
        self.stack("20261221-1200")
        self.ops.states[11] = "completed failure"
        self.ops.partial_results["20261221-1200"] = (1, "refused: every member is a culprit")
        self.loop.fill()
        self.assertTrue(self.ops.landed_before_build_returned)
        self.assertEqual(self.ops.calls[0], ("--build", "--precheck-targeted", "5"))
        self.assertIn(("--land", "20261221-1200", "--partial"), self.ops.calls)
        self.assertTrue(self.done("20261221-1200"))
        self.assertTrue(any(e.startswith("EVENT built") for e in self.events))

    def test_a_build_crash_is_raised_not_swallowed(self):
        self.ops.build_results = []
        self.ops.release.set()
        with self.assertRaises(IndexError):
            self.loop.fill()


class SlowBuildOps(FakeOps):
    """build() blocks until a land call is made, as a pre-check would block while a stack run finishes."""
    def __init__(self):
        super().__init__()
        self.release = threading.Event()
        self.landed_before_build_returned = False
        self.build_results = [(0, "dispatched; run 99")]

    def stack_land(self, args):
        res = super().stack_land(args)
        self.landed_before_build_returned = not self.release.is_set()
        self.release.set()
        return res

    def build(self, args, name):
        self.calls.append(("--build", *args))
        self.release.wait(10)
        return self.build_results.pop(0)


class Dependabot(LoopBase):
    def setUp(self):
        super().setUp()
        self.cfg.dep_order = ["10", "11"]

    def test_closed_prs_are_skipped_and_the_next_is_built(self):
        self.ops.pr_states = {"10": "MERGED"}
        self.ops.build_results = [(0, "dispatched; run 9")]
        self.loop.dep_fill()
        self.assertEqual(self.ops.calls, [("--build", "11")])
        self.assertIn("dep-built", self.events[0])

    def test_a_pr_in_an_unfinished_stack_is_waited_on_never_skipped(self):
        (self.state / "20261221-1600.json").write_text(
            json.dumps({"id": "20261221-1600", "run_id": 5, "prs": [{"pr": 10}]}), encoding="utf-8")
        self.loop.dep_fill()
        self.assertEqual(self.ops.calls, [])

    def test_a_stack_that_never_dispatched_does_not_block_the_order(self):
        (self.state / "20261221-1600.json").write_text(      # no run_id: the build failed before dispatch
            json.dumps({"id": "20261221-1600", "prs": [{"pr": 10}]}), encoding="utf-8")
        self.ops.build_results = [(0, "dispatched; run 9")]
        self.loop.dep_fill()
        self.assertEqual(self.ops.calls, [("--build", "10")])

    def test_unreadable_pr_state_stops_the_order(self):
        self.ops.pr_state = lambda n: None
        self.loop.dep_fill()
        self.assertEqual(self.ops.calls, [])


class FailedJobs(LoopBase):
    def tick_with(self, jobs, run=11):
        self.ops.failed[run] = jobs
        self.loop.tick()
        return [e for e in self.events if "job-failed" in e]

    def test_a_newly_failed_job_is_reported_once_across_ticks(self):
        self.stack("20261221-1000")
        self.assertEqual(len(self.tick_with(["lint"])), 1)
        self.assertEqual(len(self.tick_with(["lint"])), 1)
        self.assertEqual(len(self.tick_with(["lint", "unit"])), 2)
        self.assertIn("run=11: unit", self.events[-1])

    def test_a_new_loop_reads_the_seen_set_from_the_state_dir(self):
        self.stack("20261221-1000")
        self.tick_with(["lint"])
        again = LOOP.Loop(self.cfg, self.ops, self.events.append)
        again.tick()
        self.assertEqual(len([e for e in self.events if "job-failed" in e]), 1)

    def test_the_same_job_in_another_run_is_reported_again(self):
        self.stack("20261221-1000", run=11)
        self.stack("20261221-1100", run=12)
        self.ops.failed = {11: ["lint"], 12: ["lint"]}
        self.loop.tick()
        self.assertEqual(len([e for e in self.events if "job-failed" in e]), 2)

    def test_an_unreadable_run_reports_nothing_and_is_asked_again(self):
        self.stack("20261221-1000")
        self.ops.failed[11] = None
        self.loop.tick()
        self.assertEqual(self.events, [])
        self.assertEqual(len(self.tick_with(["lint"])), 1)

    def test_a_crash_before_the_replace_leaves_the_previous_seen_set_intact(self):
        final = self.state / ".failed-seen-11.json"
        LOOP.write_atomic(final, '["lint"]')
        with mock.patch.object(LOOP.os, "replace", side_effect=OSError("crash")):
            with self.assertRaises(OSError):
                LOOP.write_atomic(final, '["lint", "unit"]')
        self.assertEqual(json.loads(final.read_text(encoding="utf-8")), ["lint"])

    def events_of(self, kind="job-failed"):
        return [e for e in self.events if kind in e]

    def test_a_corrupt_or_malformed_seen_file_is_empty_and_named_once_per_run(self):
        self.stack("20261221-1000")
        for bad in ("{not json", '{"a": 1}', "[1, 2]"):
            self.seen().write_text(bad, encoding="utf-8")
            self.events.clear()
            self.loop.seen_warned.clear()
            self.assertEqual(len(self.tick_with(["lint"])), 1, bad)
            self.assertEqual(len(self.events_of("seen set unreadable")), 1, bad)
        self.seen().write_text("{bad", encoding="utf-8")
        self.loop.tick()
        self.loop.tick()
        self.assertEqual(len(self.events_of("seen set unreadable")), 1)     # one warning per run, not per tick

    def test_a_write_failure_emits_nothing_warns_once_and_the_next_tick_emits_once(self):
        self.stack("20261221-1000")
        with mock.patch.object(LOOP, "write_atomic", side_effect=OSError("disk full")):
            self.assertEqual(self.tick_with(["lint"]), [])
            self.loop.tick()
        self.assertEqual(len(self.events_of("not written")), 1)
        self.assertEqual(len(self.tick_with(["lint"])), 1)
        self.loop.tick()
        self.assertEqual(len(self.events_of()), 1)

    def test_an_unknown_run_state_neither_prunes_nor_reports(self):
        self.stack("20261221-1000")
        self.tick_with(["lint"])
        self.ops.states[11] = None
        self.loop.tick()
        self.assertTrue(self.seen().exists())
        self.assertEqual(len(self.events_of()), 1)

    def test_a_completed_then_unknown_run_does_not_re_emit_everything(self):
        self.stack("20261221-1000")
        self.tick_with(["lint"])
        self.ops.states[11] = "completed success"
        self.ops.land_results["20261221-1000"] = (LOOP.RC_SATELLITE_PENDING, "pending")
        self.loop.tick()                    # run observed completed: seen set pruned, stack retried later
        self.ops.states[11] = None
        self.loop.tick()
        self.assertEqual(len(self.events_of()), 1)

    def test_a_pruned_run_forgets_its_warning_keys(self):
        self.stack("20261221-1000")
        self.loop.seen_warned |= {("read", 11), ("write", 11), ("read", 12)}
        self.loop.prune_seen(11)
        self.assertEqual(self.loop.seen_warned, {("read", 12)})

    def test_cancelled_and_timed_out_jobs_are_reported_with_their_conclusion(self):
        self.stack("20261221-1000")
        got = self.tick_with([("build", "cancelled"), ("e2e", "timed_out")])
        self.assertEqual(len(got), 2)
        self.assertIn("build (cancelled)", got[0])
        self.assertIn("e2e (timed_out)", got[1])

    def test_the_gh_query_counts_every_conclusion_but_success_skipped_neutral(self):
        calls = []
        ops = LOOP.Ops(self.cfg)
        ops.gh = lambda *a: calls.append(a) or "lint\tfailure\nbuild\tcancelled"
        self.assertEqual(ops.failed_jobs(11), [("lint", "failure"), ("build", "cancelled")])
        argv = calls[0]
        self.assertEqual(argv[:3], ("run", "view", "11"))
        for word in ("success", "skipped", "neutral", ".conclusion"):
            self.assertIn(word, argv[-1])
        self.assertNotIn("cancelled", argv[-1])

    def test_empty_gh_output_is_no_failed_jobs_and_a_failed_read_is_none(self):
        ops = LOOP.Ops(self.cfg)
        ops.gh = lambda *a: ""
        self.assertEqual(ops.failed_jobs(11), [])
        ops.gh = lambda *a: None
        self.assertIsNone(ops.failed_jobs(11))

    def seen(self, run=11):
        return self.state / f".failed-seen-{run}.json"

    def test_the_seen_set_goes_when_its_run_completes(self):
        self.stack("20261221-1000")
        self.tick_with(["lint"])
        self.assertTrue(self.seen().exists())
        self.ops.states[11] = "completed failure"
        self.ops.partial_results["20261221-1000"] = (1, "refused")
        self.loop.tick()
        self.assertFalse(self.seen().exists())

    def test_the_seen_set_goes_when_its_stack_is_done_or_retired(self):
        self.stack("20261221-1000", run=11)
        self.stack("20261221-1100", run=12, retired="main moved")
        for run in (11, 12):
            LOOP.write_atomic(self.seen(run), '["lint"]')
        (self.state / ".done-20261221-1000").touch()
        self.loop.tick()
        self.assertFalse(self.seen(11).exists() or self.seen(12).exists())

    def test_a_failed_unlink_is_named_and_the_other_stacks_go_on(self):
        self.stack("20261221-1000", run=11, retired="x")
        self.stack("20261221-1100", run=12, retired="x")
        for run in (11, 12):
            LOOP.write_atomic(self.seen(run), '["lint"]')
        real = Path.unlink

        def flaky(path, missing_ok=False):
            if path.name == ".failed-seen-11.json":
                raise PermissionError("denied")
            return real(path, missing_ok=missing_ok)
        with mock.patch.object(Path, "unlink", flaky):
            self.loop.tick()
        self.assertTrue(any("run=11" in e and "not removed" in e for e in self.events))
        self.assertFalse(self.seen(12).exists())


class OrderFile(LoopBase):
    def prs(self, *nums):
        self.ops.prs = [{"number": n, "isDraft": False, "author": {"login": "a"}, "mergeable": "MERGEABLE"}
                        for n in nums]
        self.ops.build_results = [(0, "dispatched")]

    def built(self):
        return [int(a) for a in self.ops.calls[0][2:]]

    def test_listed_prs_come_first_in_file_order_then_the_rest_by_number(self):
        self.prs(2, 3, 5, 7, 9)
        (self.state / "order.json").write_text("[9, 5, 99, 3]", encoding="utf-8")
        self.loop.fill()
        self.assertEqual(self.built(), [9, 5, 3, 2, 7])

    def test_a_missing_file_warns_once_and_builds_by_number(self):
        self.prs(5, 3)
        (self.state / "order.json").unlink()
        self.loop.fill()
        self.assertEqual(self.built(), [3, 5])
        self.assertEqual(len([e for e in self.events if "order-file-unreadable" in e]), 1)
        self.ops.calls.clear()
        self.ops.build_results = [(0, "dispatched")]
        self.loop.fill()
        self.assertEqual(len([e for e in self.events if "order-file-unreadable" in e]), 1)

    def test_an_invalid_file_warns_by_name_and_builds_by_number(self):
        self.prs(5, 3)
        (self.state / "order.json").write_text('{"a": 1}', encoding="utf-8")
        self.loop.fill()
        self.assertEqual(self.built(), [3, 5])
        self.assertTrue(any("order-file-unreadable order.json" in e for e in self.events))

    def test_the_default_file_is_the_one_pr_coordinator_reads(self):
        cfg = LOOP.Config({"STACK_LAND_STATE": "/s", "LANDING_LOOP_REPO": "o/r"})
        self.assertEqual(cfg.order_file, Path.home() / ".claude/state/pr-coordinator/order.json")


class OrderFileEdges(OrderFile):
    def order(self, text, age=0):
        path = self.state / "order.json"
        path.write_text(text, encoding="utf-8")
        old = time.time() - age
        os.utime(path, (old, old))

    def warnings(self):
        return [e for e in self.events if "order-file" in e]

    def test_a_stale_file_falls_back_to_number_order_with_one_warning(self):
        self.prs(5, 3, 9)
        self.order("[9, 5]", age=self.cfg.order_max_age + 60)
        self.loop.fill()
        self.assertEqual(self.built(), [3, 5, 9])
        self.assertEqual(len(self.warnings()), 1)
        self.assertIn("stale", self.warnings()[0])

    def test_a_fresh_file_just_inside_the_limit_is_used(self):
        self.prs(5, 3, 9)
        self.order("[9, 5]", age=self.cfg.order_max_age - 60)
        self.loop.fill()
        self.assertEqual(self.built(), [9, 5, 3])
        self.assertEqual(self.warnings(), [])

    def test_the_max_age_is_a_setting(self):
        env = {"STACK_LAND_STATE": "/s", "LANDING_LOOP_REPO": "o/r", "LANDING_LOOP_ORDER_MAX_AGE_S": "60"}
        self.assertEqual(LOOP.Config(env).order_max_age, 60)
        self.assertEqual(LOOP.Config({**env, "LANDING_LOOP_ORDER_MAX_AGE_S": ""}).order_max_age, 86400)

    def test_a_growing_age_warns_once_per_condition_not_per_message(self):
        now = [time.time()]
        self.loop.wall = lambda: now[0]
        self.prs(5, 3)
        self.order("[5]", age=0)
        now[0] += self.cfg.order_max_age + 100
        self.loop.fill()
        self.ops.build_results = [(0, "dispatched")]
        now[0] += 500                       # the age in the message changes between ticks
        self.loop.fill()
        self.assertEqual(len([e for e in self.warnings() if "stale" in e]), 1)

    def test_only_real_ints_are_kept_and_the_rest_are_named(self):
        self.order("[1, true, 1.0, \"2\", 3]")
        order, ignored = LOOP.load_order(self.state / "order.json", 10, time.time())
        self.assertEqual((order, ignored), ([1, 3], [True, 1.0, "2"]))
        self.assertIs(type(ignored[0]), bool)

    def test_a_valid_empty_order_is_number_order_with_no_warning(self):
        self.prs(5, 3)
        self.order("[]")
        self.loop.fill()
        self.assertEqual(self.built(), [3, 5])
        self.assertEqual(self.warnings(), [])

    def test_non_int_entries_are_ignored_with_one_warning_and_the_rest_keep_order(self):
        self.prs(2, 5, 9)
        self.order('[9, "x", true, 1.5, 5]')
        self.loop.fill()
        self.assertEqual(self.built(), [9, 5, 2])
        self.assertEqual(len(self.warnings()), 1)
        self.ops.calls.clear()
        self.ops.build_results = [(0, "dispatched")]
        self.loop.fill()
        self.assertEqual(len(self.warnings()), 1)


class Contract(unittest.TestCase):
    def test_no_state_path_or_repo_is_built_in(self):
        for env in ({}, {"STACK_LAND_STATE": "/s"}, {"LANDING_LOOP_REPO": "o/r"}):
            with self.assertRaises(SystemExit) as cm:
                LOOP.Config(env)
            self.assertIn("is not set", str(cm.exception))

    def test_a_non_numeric_setting_is_named_at_start_up(self):
        base = {"STACK_LAND_STATE": "/s", "LANDING_LOOP_REPO": "o/r"}
        for k, v in (("LANDING_LOOP_DEP_ORDER", "10 x1"), ("LANDING_LOOP_SLEEP", "soon"),
                     ("LANDING_LOOP_INFLIGHT_MAX", "two")):
            with self.assertRaises(SystemExit) as cm:
                LOOP.Config({**base, k: v})
            self.assertIn(k, str(cm.exception))

    def test_no_host_or_account_is_in_the_scripts(self):
        for name in ("landing-loop", "stack-retire", "ledger-tunnel", "systemd/ledger-tunnel@.service",
                     "systemd/landing-loop.service"):
            text = (SCRIPTS / name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", name)
            self.assertNotIn("martins", text, name)


class Retire(unittest.TestCase):
    def sl(self, lock_free):
        sl = mock.Mock()
        sl.load.return_value = {"branch": "stack/x", "tip": "t"}
        sl.retire_stack.return_value = []
        sl.retire_under_lock.side_effect = lambda fn: fn() if lock_free else None
        return sl

    def test_retires_under_the_lock(self):
        sl = self.sl(True)
        self.assertTrue(RETIRE.retire(sl, "x", "why"))
        sl.retire_stack.assert_called_once_with({"branch": "stack/x", "tip": "t"}, {"stack/x": "t"}, "why")

    def test_a_held_lock_is_not_retired(self):
        sl = self.sl(False)
        self.assertFalse(RETIRE.retire(sl, "x", "why"))
        sl.retire_stack.assert_not_called()

    def test_main_exit_codes(self):
        with mock.patch.object(RETIRE, "load_stack_land"), mock.patch.object(RETIRE, "retire", return_value=False):
            self.assertEqual(RETIRE.main(["x", "why"]), 1)
        self.assertEqual(RETIRE.main(["x"]), 2)


class Tunnel(unittest.TestCase):
    def run_script(self, env):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fake = Path(tmp.name) / "ssh"
        fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$SSH_LOG"\n', encoding="utf-8")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        log = Path(tmp.name) / "log"
        full = {"PATH": f"{tmp.name}:{os.environ['PATH']}", "HOME": tmp.name, "SSH_LOG": str(log), **env}
        p = subprocess.run([str(SCRIPTS / "ledger-tunnel")], env=full, capture_output=True, text=True)
        return p, (log.read_text(encoding="utf-8").splitlines() if log.exists() else [])

    def test_it_prepares_the_far_socket_without_blind_removal_then_forwards_it(self):
        p, calls = self.run_script({"LEDGER_TUNNEL_TARGET": "u@h", "LEDGER_TUNNEL_SOCKET": "/s/redis.sock",
                                    "LEDGER_TUNNEL_KEY": "/k"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("mkdir -p", calls[0])
        self.assertIn("connect", calls[0])               # unlinked only when nothing listens on it
        self.assertNotIn("rm -f", calls[0])
        self.assertIn("-i /k", calls[0])
        self.assertTrue(calls[1].startswith("-N "))
        self.assertIn("-R /s/redis.sock:/s/redis.sock", calls[1])
        self.assertIn("ExitOnForwardFailure=yes", calls[1])
        self.assertTrue(calls[1].endswith("u@h"))

    def test_the_far_socket_is_unlinked_only_when_nothing_listens(self):
        p, calls = self.run_script({"LEDGER_TUNNEL_TARGET": "u@h", "LEDGER_TUNNEL_SOCKET": "/s/redis.sock"})
        self.assertIn("ConnectionRefusedError", calls[0])
        self.assertIn("FileNotFoundError", calls[0])
        self.assertNotIn("except OSError", calls[0])

    def test_a_missing_socket_is_refused_never_derived_from_home(self):
        p, calls = self.run_script({"LEDGER_TUNNEL_TARGET": "u@h"})
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("LEDGER_TUNNEL_SOCKET", p.stderr)
        self.assertEqual(calls, [])

    def test_a_missing_target_is_refused(self):
        p, calls = self.run_script({})
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("LEDGER_TUNNEL_TARGET", p.stderr)
        self.assertEqual(calls, [])

    def test_the_unit_restarts_always_and_starts_at_login(self):
        unit = (SCRIPTS / "systemd/ledger-tunnel@.service").read_text(encoding="utf-8")
        self.assertIn("Restart=always", unit)
        self.assertIn("WantedBy=default.target", unit)
        self.assertIn("EnvironmentFile=%h/.config/ledger-tunnel/%i.env", unit)

    def test_the_units_escape_the_dollars_systemd_would_expand(self):
        for name in ("ledger-tunnel@.service", "landing-loop.service"):
            exec_line = next(l for l in (SCRIPTS / "systemd" / name).read_text(encoding="utf-8").splitlines()
                             if l.startswith("ExecStart="))
            self.assertNotRegex(exec_line, r"(?<!\$)\$\{|(?<!\$)\$HOME", name)


class LoopMain(LoopBase):
    """The daemon loop: a crashing phase is reported and does not stop the others."""
    def test_a_crashing_phase_is_named_and_the_next_phase_still_runs(self):
        ran = []
        self.loop.tick = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        self.loop.fill = lambda: ran.append("fill")
        self.loop.dep_fill = lambda: ran.append("dep")
        with mock.patch.object(LOOP.traceback, "print_exc"):
            self.assertEqual(self.loop.once(), 1)
        self.assertEqual(ran, ["fill", "dep"])
        self.assertIn("EVENT loop-error", self.events[0])

    def test_runs_time_out_as_infra_not_as_a_verdict(self):
        ops = LOOP.Ops(self.cfg)
        with mock.patch.object(LOOP.subprocess, "run", side_effect=LOOP.subprocess.TimeoutExpired("x", 1)):
            self.assertIsNone(ops.gh("pr", "list"))
            self.cfg.retire_tries = 1
            self.assertFalse(ops.retire("sid", "r"))

    def test_a_grandchild_holding_the_pipes_cannot_hang_a_timed_out_run(self):
        fake = Path(self.tmp.name) / "fake-land"
        fake.write_text("#!/bin/sh\nsleep 30 &\necho started\nsleep 30\n", encoding="utf-8")
        fake.chmod(0o755)
        self.cfg.land_timeout = 1
        t0 = time.time()
        rc, text = LOOP.Ops(self.cfg).run([str(fake)], Path(self.tmp.name) / "o.log")
        self.assertLess(time.time() - t0, 15)
        self.assertEqual(rc, LOOP.RC_INFRA)
        self.assertIn("timed out", text)

    def test_a_descendant_that_left_the_group_cannot_hold_the_read_forever(self):
        fake = Path(self.tmp.name) / "fake-land2"
        fake.write_text("#!/bin/sh\necho partial\nsetsid sleep 5 &\nsleep 30\n", encoding="utf-8")
        fake.chmod(0o755)
        self.cfg.land_timeout, self.cfg.kill_grace = 1, 1
        t0 = time.time()
        rc, text = LOOP.Ops(self.cfg).run([str(fake)], Path(self.tmp.name) / "o.log")
        self.assertLess(time.time() - t0, 15)
        self.assertEqual(rc, LOOP.RC_INFRA)
        self.assertIn("partial", text)
        self.assertIn("timed out", text)

    def test_a_timed_out_run_gets_sigterm_first_so_its_cleanup_runs(self):
        """#359: stack-land gives its slot back on SIGTERM; a SIGKILL alone would leave it held until its TTL."""
        fake = Path(self.tmp.name) / "fake-land4"
        fake.write_text("#!/bin/sh\ntrap 'echo cleaned up; exit 76' TERM\necho started\nsleep 30 &\nwait $!\n",
                        encoding="utf-8")
        fake.chmod(0o755)
        self.cfg.land_timeout, self.cfg.kill_grace = 1, 5
        t0 = time.time()
        rc, text = LOOP.Ops(self.cfg).run([str(fake)], Path(self.tmp.name) / "o.log")
        self.assertLess(time.time() - t0, 15)
        self.assertEqual(rc, LOOP.RC_INFRA)
        self.assertIn("cleaned up", text)
        self.assertIn("timed out", text)

    def test_a_run_that_ignores_sigterm_is_killed_after_the_grace(self):
        fake = Path(self.tmp.name) / "fake-land5"
        fake.write_text("#!/bin/sh\ntrap '' TERM\necho started\nsleep 30\n", encoding="utf-8")
        fake.chmod(0o755)
        self.cfg.land_timeout, self.cfg.kill_grace = 1, 1
        t0 = time.time()
        rc, text = LOOP.Ops(self.cfg).run([str(fake)], Path(self.tmp.name) / "o.log")
        self.assertLess(time.time() - t0, 15)
        self.assertEqual(rc, LOOP.RC_INFRA)
        self.assertIn("started", text)

    def test_an_exception_during_the_read_kills_the_child(self):
        fake = Path(self.tmp.name) / "fake-land3"
        fake.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        fake.chmod(0o755)
        seen = []
        real = LOOP.subprocess.Popen

        def popen(*a, **kw):
            seen.append(real(*a, **kw))
            return seen[-1]
        with mock.patch.object(LOOP.subprocess, "Popen", popen), \
                mock.patch.object(real, "communicate", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                LOOP.Ops(self.cfg).run([str(fake)], Path(self.tmp.name) / "o.log")
        self.assertIsNotNone(seen[0].poll())      # reaped: the child is not left running

    def test_a_config_error_exits_2_which_the_unit_does_not_restart(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(LOOP.main([]), 2)
        unit = (SCRIPTS / "systemd/landing-loop.service").read_text(encoding="utf-8")
        self.assertIn("RestartPreventExitStatus=2", unit)
        self.assertRegex(unit, r"TimeoutStopSec=\d+")


if __name__ == "__main__":
    unittest.main()
