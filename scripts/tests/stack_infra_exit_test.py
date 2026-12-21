"""#275: a land/build refused for an INFRASTRUCTURE reason (ledger, GitHub, the stack lock, a slot) exits INFRA_RC,
never the plain refusal code, so the landing loop retries instead of writing its done marker. Pure: all faked."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import argparse, contextlib, importlib.machinery, importlib.util, io, subprocess, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("stack_land_infra", "stack-land")
LOOP = load("landing_loop_infra", "landing-loop")


def code_of(fn, *a, **kw):
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO())):
        try:
            fn(*a, **kw)
        except SystemExit as e:
            return e.code, err.getvalue()
    return None, err.getvalue()


class Contract(unittest.TestCase):
    def test_the_loop_and_stack_land_agree_on_the_codes(self):
        self.assertEqual(LOOP.RC_INFRA, SL.INFRA_RC)
        self.assertEqual(LOOP.RC_SATELLITE_PENDING, SL.SATELLITE_PENDING_RC)

    def test_the_infra_code_is_distinct_from_every_other_documented_code(self):
        self.assertNotIn(SL.INFRA_RC, (0, 1, 2, 4, SL.SATELLITE_PENDING_RC))

    def test_an_empty_reason_is_never_printed(self):
        rc, err = code_of(SL.infra_die, "")
        self.assertEqual(rc, SL.INFRA_RC)
        self.assertTrue(err.strip())


class LedgerProbe(unittest.TestCase):
    def probe(self, **kw):
        pcm = mock.Mock()
        pcm._redis.return_value.ping = mock.Mock(**kw)
        with mock.patch.object(SL, "pc", return_value=pcm):
            return code_of(SL.ledger_probe)

    def test_a_reachable_ledger_passes(self):
        self.assertEqual(self.probe(return_value=True)[0], None)

    def test_a_dropped_connection_is_infra_with_a_reason(self):
        import redis
        rc, err = self.probe(side_effect=redis.exceptions.ConnectionError("socket gone"))
        self.assertEqual(rc, SL.INFRA_RC)
        self.assertIn("ledger unavailable", err)
        self.assertIn("socket gone", err)

    def test_the_ix_helper_exit_text_is_the_reason(self):
        rc, err = self.probe(side_effect=SystemExit("ix: redis-stack-server not found on PATH"))
        self.assertEqual(rc, SL.INFRA_RC)
        self.assertIn("redis-stack-server not found", err)

    def test_an_integer_exit_is_not_swallowed(self):
        self.assertEqual(self.probe(side_effect=SystemExit(3))[0], 3)

    def test_main_maps_a_ledger_error_mid_run_to_infra(self):
        import redis
        with mock.patch.object(SL, "build_parser"), mock.patch.object(
                SL, "dispatch", side_effect=redis.exceptions.TimeoutError("slow")):
            rc, err = code_of(SL.main)
        self.assertEqual(rc, SL.INFRA_RC)
        self.assertIn("ledger unavailable", err)


class Gates(unittest.TestCase):
    ST = {"id": "s1", "prs": [{"pr": 1, "head": "h1"}], "landed": []}

    def gates(self, refusal):
        with mock.patch.object(SL, "reconcile_merged"), mock.patch.object(SL, "live_main", return_value="m"), \
                mock.patch.object(SL, "require_main_at_base"), \
                mock.patch.object(SL, "findings_gates", return_value={}), \
                mock.patch.object(SL, "member_refusal",
                                                                                  return_value=refusal):
            return code_of(SL.member_gates, dict(self.ST), reconcile=True)

    def test_a_transient_member_refusal_is_infra(self):
        rc, err = self.gates(("findings-gate", "#1: pending", {}, True))
        self.assertEqual(rc, SL.INFRA_RC)
        self.assertIn("refused by gate findings-gate", err)

    def test_a_verdict_member_refusal_keeps_the_plain_code(self):
        self.assertEqual(self.gates(("pr-checks", "#1: ledger hold", {}, False))[0], 1)

    def test_an_unreadable_main_tip_is_infra(self):
        with mock.patch.object(SL, "reconcile_merged"), mock.patch.object(SL, "live_main", return_value=""):
            rc, err = code_of(SL.member_gates, dict(self.ST))
        self.assertEqual(rc, SL.INFRA_RC)
        self.assertIn("main tip unreadable", err)


class ReportAndLock(unittest.TestCase):
    ST = {"id": "s1", "prs": [{"pr": 1}], "landed": []}

    def report(self, problem):
        with contextlib.redirect_stdout(io.StringIO()):
            return SL.land_report(self.ST, problem)

    def test_a_timed_out_step_stops_the_land_with_infra(self):
        self.assertEqual(self.report(SL.InfraProblem("#1 refused by gate step-timeout: x")), SL.INFRA_RC)

    def test_a_refusal_about_the_stack_stays_one(self):
        self.assertEqual(self.report("#1 refused by gate main-moved: ..."), 1)

    def test_a_clean_land_is_zero(self):
        self.assertEqual(self.report(None), 0)

    def test_a_timeout_in_land_one_is_an_infra_problem(self):
        with mock.patch.object(SL, "merge_refusal", side_effect=subprocess.TimeoutExpired(["gh", "x"], 5)):
            why = SL.land_one({"id": "s", "base": "b"}, {"pr": 1, "head": "h"})
        self.assertIsInstance(why, SL.InfraProblem)

    def test_every_slot_taken_is_infra(self):
        a = argparse.Namespace(rebuild_red=False, build=True, plan=False, on=None, prs=[1], max=8)
        with mock.patch.object(SL, "inflight_stacks", return_value=[{"id": "a"}, {"id": "b"}]), \
                mock.patch.object(SL, "red_pending_stacks", return_value=[]), \
                mock.patch.object(SL, "slot_refusal", return_value="2 stacks in flight"):
            rc, err = code_of(SL.plan_build_pass, a)
        self.assertEqual(rc, SL.INFRA_RC)
        self.assertIn("2 stacks in flight", err)


class GithubReads(unittest.TestCase):
    def facts(self, message):
        ps = mock.Mock()
        ps.PRStateError = type("PRStateError", (RuntimeError,), {})
        ps.pr_record.side_effect = ps.PRStateError(message)
        with mock.patch.object(SL, "pr_state_mod", return_value=ps):
            return code_of(SL.pr_facts, 5)

    def test_a_rate_limit_or_a_5xx_is_infra(self):
        for text in ("GitHub core rate limit exceeded; resets 10:00", "gh api x failed: HTTP 502: Bad Gateway"):
            self.assertEqual(self.facts(text)[0], SL.INFRA_RC, text)

    def test_a_404_is_a_plain_refusal(self):
        self.assertEqual(self.facts("gh api x failed: HTTP 404: Not Found")[0], 1)


class BusyAbort(unittest.TestCase):
    """A load refusal partway through a pre-check names its reason and is infrastructure, not a member failure."""
    def test_a_busy_host_is_infra_with_its_reason(self):
        rc, err = code_of(SL.refuse_busy, "load 9.1 on 4 cpus;")
        self.assertEqual(rc, SL.INFRA_RC)
        self.assertIn("hardware limit (load 9.1 on 4 cpus;)", err)

    def test_a_worker_abort_carries_the_dies_message_and_code(self):
        try:
            SL.refuse_busy("load 9.1")
        except SystemExit as e:
            code, text = SL.abort_of(e)
        self.assertEqual(code, SL.INFRA_RC)
        self.assertIn("hardware limit (load 9.1)", text)

    def test_the_abort_report_names_the_reason_and_says_it_is_infrastructure(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            why = "PRECHECK REFUSED: the host is at its hardware limit (load 9)"
            SL.raise_aborted([(23496, SL.INFRA_RC, why)], [23497])
        self.assertEqual(cm.exception.code, SL.INFRA_RC)
        self.assertIn("at its hardware limit (load 9)", err.getvalue())
        self.assertIn("infrastructure", err.getvalue())

    def test_an_exit_without_a_message_keeps_the_code_text(self):
        self.assertEqual(SL.abort_of(SystemExit(2)), (2, "exit code 2"))


class FindingsAtOnce(unittest.TestCase):
    """#176: the findings gates of a stack's members overlap; a result is used once, never fetched again."""
    def test_every_gate_runs_concurrently(self):
        import threading
        barrier = threading.Barrier(3, timeout=5)
        pcm = mock.Mock()
        pcm.sh_rc.side_effect = lambda *a, **k: (barrier.wait(), (0, "ok " + a[2], ""))[1]
        with mock.patch.object(SL, "pc", return_value=pcm):
            got = SL.findings_gates([1, 2, 3])
        self.assertEqual(sorted(got), [1, 2, 3])               # all three waited at the barrier together
        self.assertEqual(got[2], (0, "ok 2", ""))

    def test_one_members_failure_does_not_hide_the_others_and_raises_in_member_order(self):
        def sh_rc(_exe, _flag, n, **kw):
            if n in ("2", "3"):
                raise RuntimeError(f"gate {n} broke")
            return (0, "ok", "")
        pcm = mock.Mock()
        pcm.sh_rc.side_effect = sh_rc
        with mock.patch.object(SL, "pc", return_value=pcm):
            got = SL.findings_gates([1, 2, 3])
        self.assertEqual(got[1], (0, "ok", ""))
        self.assertIsInstance(got[2], RuntimeError)
        self.assertIsInstance(got[3], RuntimeError)
        facts = {"headRefOid": "h", "labels": []}
        with mock.patch.object(SL, "pr_facts", return_value=facts), mock.patch.object(SL, "check_pr", return_value=[]):
            self.assertIsNone(SL.member_refusal({"pr": 1, "head": "h"}, findings=got)[0])
            with self.assertRaisesRegex(RuntimeError, "gate 2"):
                SL.member_refusal({"pr": 2, "head": "h"}, findings=got)

    def test_the_coordinator_module_is_loaded_before_the_workers_start(self):
        loads = []
        pcm = mock.Mock()
        pcm.sh_rc.return_value = (0, "ok", "")
        with mock.patch.object(SL, "pc", side_effect=lambda: (loads.append(1), pcm)[1]):
            SL.findings_gates([1, 2, 3])
        self.assertEqual(len(loads), 1)

    def test_a_member_that_fails_an_earlier_gate_gets_no_findings_wait(self):
        st = {"prs": [{"pr": 1, "head": "h"}, {"pr": 2, "head": "h"}], "landed": []}
        facts = {"headRefOid": "h", "labels": []}
        waited = []
        with mock.patch.object(SL, "reconcile_merged"), mock.patch.object(SL, "live_main", return_value="m"), \
                mock.patch.object(SL, "require_main_at_base"), mock.patch.object(SL, "pr_facts", return_value=facts), \
                mock.patch.object(SL, "check_pr",
                                  side_effect=lambda n, f, metadata: ["ledger hold"] if n == 1 else []), \
                mock.patch.object(SL, "findings_gates", side_effect=lambda prs: (waited.extend(prs), {})[1]), \
                mock.patch.object(SL, "pc"), mock.patch.object(SL, "satellite_problem", return_value=(None,)):
            rc, _ = code_of(SL.member_gates, st)
        self.assertEqual(waited, [2])
        self.assertEqual(rc, 1)

    def test_member_refusal_uses_the_prefetched_result_and_does_not_call_again(self):
        facts = {"headRefOid": "h", "labels": []}
        with mock.patch.object(SL, "pr_facts", return_value=facts), \
                mock.patch.object(SL, "check_pr", return_value=[]), \
                mock.patch.object(SL, "pc") as pcm:
            gate = SL.member_refusal({"pr": 7, "head": "h"}, findings={7: (1, "findings gate: failure", "")})[0]
        self.assertEqual(gate, "findings-gate")
        pcm.return_value.sh_rc.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class NarrowedInfra(unittest.TestCase):
    def test_only_reachability_errors_are_ledger_unavailable(self):
        import redis
        errs = SL.ledger_errors()
        self.assertTrue(issubclass(redis.exceptions.ConnectionError, errs))
        self.assertTrue(issubclass(redis.exceptions.TimeoutError, errs))
        self.assertFalse(issubclass(redis.exceptions.ResponseError, errs))
        self.assertFalse(issubclass(redis.exceptions.DataError, errs))

    def test_an_uncaught_exception_exits_infra_with_a_traceback_never_a_verdict(self):
        err = io.StringIO()
        with mock.patch.object(SL, "dispatch", side_effect=KeyError("boom")), mock.patch.object(SL, "build_parser"), \
                contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            SL.main()
        self.assertEqual(cm.exception.code, SL.INFRA_RC)
        self.assertIn("KeyError", err.getvalue())
        self.assertIn("uncaught error", err.getvalue())

    def test_a_pr_text_alone_is_not_an_unavailable_github(self):
        self.assertFalse(SL.GITHUB_UNAVAILABLE_RE.search("#5: PR title says the request timed out"))
        self.assertTrue(SL.GITHUB_UNAVAILABLE_RE.search("gh api repos/o/r/pulls/5 failed: HTTP 502 Bad Gateway"))
        self.assertTrue(SL.GITHUB_UNAVAILABLE_RE.search("API rate limit exceeded; resets at 12:00"))
