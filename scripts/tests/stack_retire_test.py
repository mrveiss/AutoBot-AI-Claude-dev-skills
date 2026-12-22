"""#183: stack-land retires its own stack/* branches (non-green run, rebuild, failed pre-check), tips recorded first,
deletes leased on the recorded tip, outcomes recorded per branch."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import datetime, fcntl, importlib.machinery, importlib.util, json, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_retire", "stack-land")
A, B, C = "a" * 40, "b" * 40, "c" * 40
REFUSED = {"verdict": "refused"}          # a recorded partial-land verdict: the red stack is no longer pending


def stack(sid="20261213-1400", prs=(1, 2), **kw):
    return {"id": sid, "branch": f"stack/{sid}", "tip": A, "run_id": 7, "landed": [],
            "created": SL.datetime.datetime.now().isoformat(), "prs": [{"pr": n} for n in prs], **kw}


class FakeRemote(unittest.TestCase):
    """git() against an in-memory origin: ls-remote, leased delete, plain delete."""
    def setUp(self):
        self.remote, self.events, self.rc, self.ls_rc, self.move_after_check = {}, [], {}, None, False
        for p in (mock.patch.object(SL, "git", side_effect=self.git),
                  mock.patch.object(SL, "save", side_effect=lambda st: self.events.append(("save", json.dumps(st))))):
            p.start()
            self.addCleanup(p.stop)

    def git(self, *a, **k):
        if a[0] == "ls-remote":
            return self.ls_remote(a[-1].replace("refs/heads/", ""))
        if a[:2] == ("push", "origin") and "--delete" in a:
            return self.delete(a)
        return (0, "", "")

    def ls_remote(self, br):
        if self.ls_rc:
            return self.ls_rc
        out = f"{self.remote[br]}\trefs/heads/{br}" if br in self.remote else ""
        if self.move_after_check and br in self.remote:
            self.remote[br] = C            # force-pushed between the check and the delete
        return (0, out, "")

    def delete(self, a):
        br, lease = a[-1], [x for x in a if x.startswith("--force-with-lease=")]
        if lease and lease[0] != f"--force-with-lease=refs/heads/{br}:{self.remote.get(br)}":
            self.events.append(("rejected", br))
            return (1, "", "! [rejected] (stale info)")
        if br in self.rc:
            return self.rc[br]
        self.events.append(("delete", br, bool(lease)))
        self.remote.pop(br, None)
        return (0, "", "")

    def deleted(self):
        return [e[1] for e in self.events if e[0] == "delete"]

    def saved(self):
        return [json.loads(e[1]) for e in self.events if e[0] == "save"]


class Retire(FakeRemote):
    def setUp(self):
        super().setUp()
        self.remote = {"stack/20261213-1400": A}

    def test_red_run_records_the_tip_before_deleting(self):
        st = stack(rerun=True, partial_verdict=REFUSED)
        self.assertEqual(SL.retire_if_concluded(st, "completed", "failure"), [])
        kinds = [e[0] for e in self.events]
        self.assertLess(kinds.index("save"), kinds.index("delete"))
        self.assertEqual(self.saved()[0]["retired"]["tips"], {"stack/20261213-1400": A})
        self.assertTrue(st["retired"]["done"])

    def test_a_red_stack_with_a_pending_partial_land_is_not_retired_even_after_its_rerun(self):
        st = stack(rerun=True)                                    # red, re-run done, no partial verdict yet
        self.assertEqual(SL.retire_if_concluded(st, "completed", "failure"), [])
        self.assertEqual(self.events, [])
        st["partial_verdict"] = {"verdict": "refused"}            # the verdict releases it
        SL.retire_if_concluded(st, "completed", "failure")
        self.assertEqual(self.deleted(), ["stack/20261213-1400"])

    def test_a_red_stack_with_no_verdict_past_the_age_cap_is_retired(self):
        old = SL.datetime.datetime.now() - SL.datetime.timedelta(hours=SL.INFLIGHT_MAX_AGE_HOURS + 1)
        st = stack(rerun=True, created=old.isoformat())
        SL.retire_if_concluded(st, "completed", "failure")
        self.assertEqual(self.deleted(), ["stack/20261213-1400"])

    def test_delete_is_leased_on_the_recorded_tip(self):
        SL.retire_if_concluded(stack(rerun=True, partial_verdict=REFUSED), "completed", "failure")
        self.assertEqual(self.events[-2][:3], ("delete", "stack/20261213-1400", True))

    def test_ref_moved_after_the_check_is_rejected_by_the_lease_as_a_named_warning(self):
        self.move_after_check = True
        st = stack(rerun=True, partial_verdict=REFUSED)
        warn = SL.retire_if_concluded(st, "completed", "failure")
        self.assertEqual(self.deleted(), [])
        self.assertEqual(self.remote["stack/20261213-1400"], C)
        self.assertEqual(len(warn), 1)
        self.assertIn("stack/20261213-1400: moved since the check (lease rejected)", warn[0])
        self.assertFalse(st["retired"]["done"])

    def test_ls_remote_failure_is_a_warning_not_a_gone_ref(self):
        self.ls_rc = (128, "", "fatal: unable to access")
        st = stack(rerun=True, partial_verdict=REFUSED)
        warn = SL.retire_if_concluded(st, "completed", "failure")
        self.assertEqual(warn, ["stack/20261213-1400: ls-remote failed: fatal: unable to access"])
        self.assertFalse(st["retired"]["done"])
        self.assertEqual(st["retired"]["gone"], [])

    def test_remote_tip_distinguishes_gone_from_unreadable(self):
        w = []
        self.assertEqual(SL.remote_tip("stack/nope", w), "")
        self.assertEqual(w, [])
        self.ls_rc = (1, "", "boom")
        self.assertIsNone(SL.remote_tip("stack/x", w))
        self.assertEqual(w, ["stack/x: ls-remote failed: boom"])

    def test_failed_branch_is_retried_on_the_next_status(self):
        self.rc = {"stack/20261213-1400": (1, "", "permission denied")}
        st = stack(rerun=True, partial_verdict=REFUSED)
        warn = SL.retire_if_concluded(st, "completed", "failure")
        self.assertEqual(warn, ["stack/20261213-1400: permission denied"])
        self.assertFalse(st["retired"]["done"])
        self.rc = {}
        self.assertEqual(SL.retire_if_concluded(st, "completed", "failure"), [])
        self.assertTrue(st["retired"]["done"])
        self.assertEqual(self.deleted(), ["stack/20261213-1400"])
        self.assertEqual(SL.retire_if_concluded(st, "completed", "failure"), [])
        self.assertEqual(self.deleted(), ["stack/20261213-1400"])         # done: never touched again

    def test_only_the_remaining_branch_is_retried(self):
        st = stack(rerun=True, partial_verdict=REFUSED)
        self.remote["stack/p"] = B
        self.rc = {"stack/p": (1, "", "denied")}
        SL.retire_branches(st, {"stack/20261213-1400": A, "stack/p": B}, "t")
        self.assertEqual(st["retired"]["gone"], ["stack/20261213-1400"])
        self.rc = {}
        SL.retire_if_concluded(st, "completed", "failure")
        self.assertEqual(self.deleted(), ["stack/20261213-1400", "stack/p"])
        self.assertTrue(st["retired"]["done"])

    def test_cancelled_run_is_non_green_and_has_no_rerun_to_wait_for(self):
        SL.retire_if_concluded(stack(), "completed", "cancelled")
        self.assertEqual(self.deleted(), ["stack/20261213-1400"])

    def test_red_run_whose_one_rerun_is_still_to_come_keeps_its_branch(self):
        for concl in SL.RED_CONCLUSIONS:
            self.assertEqual(SL.retire_if_concluded(stack(), "completed", concl), [])
        self.assertEqual(self.events, [])

    def test_queued_or_in_progress_run_is_never_deleted(self):
        for status in ("queued", "in_progress", "waiting"):
            st = stack(rerun=True, partial_verdict=REFUSED)
            self.assertEqual(SL.retire_if_concluded(st, status, ""), [])
        self.assertEqual(self.events, [])

    def test_green_run_keeps_the_branch_for_land(self):
        SL.retire_if_concluded(stack(), "completed", "success")
        self.assertEqual(self.events, [])

    def test_bisecting_stack_keeps_its_branch(self):
        SL.retire_if_concluded(stack(rerun=True, bisect={"probes": {}}), "completed", "failure")
        self.assertEqual(self.events, [])

    def test_a_fully_retired_stack_is_not_retired_twice(self):
        SL.retire_if_concluded(stack(retired={"tips": {}, "done": True}), "completed", "cancelled")
        self.assertEqual(self.events, [])

    def test_a_moved_branch_is_not_ours_and_is_left_alone(self):
        self.remote["stack/20261213-1400"] = B
        warn = SL.retire_if_concluded(stack(rerun=True, partial_verdict=REFUSED), "completed", "failure")
        self.assertEqual(self.deleted(), [])
        self.assertIn("left alone", warn[0])

    def test_a_branch_outside_stack_prefix_is_never_deleted(self):
        self.remote["feature/x"] = A
        warn = SL.retire_branches(stack(), {"feature/x": A}, "test")
        self.assertEqual(self.deleted(), [])
        self.assertEqual(len(warn), 1)

    def test_an_already_gone_branch_is_not_a_failure(self):
        self.remote.clear()
        st = stack(rerun=True, partial_verdict=REFUSED)
        self.assertEqual(SL.retire_if_concluded(st, "completed", "failure"), [])
        self.assertEqual(self.deleted(), [])
        self.assertTrue(st["retired"]["done"])

    def test_probes_are_retired_with_their_recorded_tips(self):
        st = stack(bisect={"probes": {"1": {"branch": "stack/20261213-1400-p1", "tip": C}}})
        self.remote["stack/20261213-1400-p1"] = C
        SL.retire_branches(st, SL.stack_tips(st), "split finished")
        self.assertEqual(self.deleted(), ["stack/20261213-1400", "stack/20261213-1400-p1"])
        self.assertEqual(self.saved()[0]["retired"]["tips"]["stack/20261213-1400-p1"], C)

    def test_cleanup_rechecks_a_branch_recorded_as_gone_and_recreated(self):
        st = stack(rerun=True, partial_verdict=REFUSED)
        SL.retire_branches(st, {"stack/20261213-1400": A}, "t")
        self.assertEqual(st["retired"]["gone"], ["stack/20261213-1400"])
        self.remote["stack/20261213-1400"] = A                    # recreated under the same name
        SL.retire_branches(st, {"stack/20261213-1400": A}, "t")
        self.assertEqual(self.deleted(), ["stack/20261213-1400"])  # trusting `gone`: not looked at again
        SL.retire_branches(st, {"stack/20261213-1400": A}, "t", recheck=True)
        self.assertEqual(self.deleted(), ["stack/20261213-1400"] * 2)

    def test_cleanup_recheck_still_leases_a_branch_recreated_elsewhere(self):
        st = stack(rerun=True, partial_verdict=REFUSED)
        SL.retire_branches(st, {"stack/20261213-1400": A}, "t")
        self.remote["stack/20261213-1400"] = B                    # someone else's branch of the same name
        warn = SL.retire_branches(st, {"stack/20261213-1400": A}, "t", recheck=True)
        self.assertEqual(self.deleted(), ["stack/20261213-1400"])      # only the first retire deleted anything
        self.assertIn("left alone", warn[0])
        self.assertEqual(self.remote["stack/20261213-1400"], B)
        self.assertFalse(st["retired"]["done"])

    def test_red_run_inside_the_grace_period_keeps_its_branch(self):
        now, grace = 1_000_000.0, 3600 * SL.RETIRE_GRACE_HOURS
        with mock.patch.object(SL.time, "time", return_value=now):
            self.assertEqual(SL.retire_if_concluded(stack(), "completed", "failure", lambda: now - grace + 1), [])
        self.assertEqual(self.events, [])

    def test_red_run_at_the_grace_boundary_is_retired(self):
        now, grace = 1_000_000.0, 3600 * SL.RETIRE_GRACE_HOURS
        with mock.patch.object(SL.time, "time", return_value=now):
            done = stack(partial_verdict=REFUSED)
            self.assertEqual(SL.retire_if_concluded(done, "completed", "failure", lambda: now - grace), [])
        self.assertEqual(self.deleted(), ["stack/20261213-1400"])

    def test_unreadable_completion_time_keeps_the_branch_with_a_warning(self):
        warn = SL.retire_if_concluded(stack(partial_verdict=REFUSED), "completed", "failure", lambda: None)
        self.assertEqual(self.events, [])
        self.assertIn("completion time unreadable", warn[0])

    def test_grace_hours_come_from_the_environment(self):
        src = (SCRIPTS / "stack-land").read_text(encoding="utf-8")
        self.assertIn('RETIRE_GRACE_HOURS = env_float("STACK_RETIRE_GRACE_HOURS", 24)', src)

    def test_warnings_go_to_stderr(self):
        with mock.patch("builtins.print") as pr:
            SL.warn_out(["stack/x: boom"])
        pr.assert_called_once_with("WARNING: stack/x: boom", file=SL.sys.stderr)


class Supersede(FakeRemote):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run, self.remote = {}, {}
        for p in (mock.patch.object(SL, "STATE", Path(self.tmp.name)),
                  mock.patch.object(SL, "run_info", side_effect=self.info)):
            p.start()
            self.addCleanup(p.stop)

    def info(self, st):
        r = self.run.get(st["id"], ("completed", "failure", "", ""))
        if r == "die":
            raise SystemExit(1)
        return r

    def put(self, st, push=True):
        (Path(self.tmp.name) / f"{st['id']}.json").write_text(json.dumps(st), encoding="utf-8")
        if push:
            self.remote[st["branch"]] = st["tip"]

    def new(self, prs=(1, 2)):
        return stack("20261213-1500", prs)

    def test_older_red_stack_with_a_shared_pr_is_retired_through_the_real_helper(self):
        self.put(stack("20261213-1400", (1, 9), partial_verdict=REFUSED))
        self.assertEqual(SL.supersede_older(self.new()), [])
        self.assertEqual(self.deleted(), ["stack/20261213-1400"])
        self.assertEqual(self.saved()[0]["retired"]["tips"], {"stack/20261213-1400": A})
        self.assertEqual(self.saved()[0]["retired"]["reason"], "superseded by stack 20261213-1500")

    def test_a_red_stack_whose_partial_land_is_pending_is_not_superseded(self):
        self.put(stack("20261213-1400", (1, 9)))                # concluded red, no partial verdict yet
        self.assertEqual(SL.supersede_older(self.new()), [])
        self.assertEqual(self.events, [])

    def test_a_red_stack_past_the_age_cap_is_superseded_again(self):
        old = SL.datetime.datetime.now() - SL.datetime.timedelta(hours=SL.INFLIGHT_MAX_AGE_HOURS + 1)
        self.put(stack("20261213-1400", (1, 9), created=old.isoformat()))
        SL.supersede_older(self.new())
        self.assertEqual(self.deleted(), ["stack/20261213-1400"])

    def test_a_green_stack_is_never_superseded(self):
        self.put(stack("20261213-1400", (1,)))
        self.run["20261213-1400"] = ("completed", "success", "", "")
        SL.supersede_older(self.new())
        self.assertEqual(self.events, [])

    def test_a_newer_or_equal_stack_is_never_superseded(self):
        self.put(stack("20261213-1600", (1,)))
        self.put(stack("20261213-1500", (1,)))
        SL.supersede_older(self.new())
        self.assertEqual(self.events, [])

    def test_disjoint_pr_sets_are_left_alone(self):
        self.put(stack("20261213-1400", (8, 9)))
        SL.supersede_older(self.new())
        self.assertEqual(self.events, [])

    def test_a_run_still_in_progress_is_never_retired(self):
        self.put(stack("20261213-1400", (1,)))
        self.run["20261213-1400"] = ("in_progress", "", "", "")
        SL.supersede_older(self.new())
        self.assertEqual(self.events, [])

    def test_landed_retired_bisecting_and_undispatched_stacks_are_skipped(self):
        self.put(stack("20261213-1001", (1,), landed=[1]))
        self.put(stack("20261213-1002", (1,), retired={"tips": {}, "done": True}))
        self.put(stack("20261213-1003", (1,), bisect={"probes": {}}))
        self.put(stack("20261213-1004", (1,), run_id=None))
        SL.supersede_older(self.new())
        self.assertEqual(self.events, [])

    def test_a_corrupt_or_unreadable_stack_is_a_named_warning_and_the_rest_go_on(self):
        (Path(self.tmp.name) / "20261213-1000.json").write_text("{not json", encoding="utf-8")
        self.put(stack("20261213-1100", (1,)))
        self.run["20261213-1100"] = "die"
        self.put(stack("20261213-1200", (1,), partial_verdict=REFUSED))
        warn = SL.supersede_older(self.new())
        self.assertEqual(len(warn), 2)
        self.assertTrue(warn[0].startswith("20261213-1000: not superseded"))
        self.assertTrue(warn[1].startswith("20261213-1100: not superseded"))
        self.assertEqual(self.deleted(), ["stack/20261213-1200"])


class NeedBranch(FakeRemote):
    """What needs a retired stack's own branch dies with the recorded tip and the restore command."""
    def retired(self):
        return stack(rerun=False, retired={"reason": "grace over", "tips": {"stack/20261213-1400": B}, "done": True})

    def die_msg(self, fn):
        with mock.patch("builtins.print") as pr, self.assertRaises(SystemExit):
            fn()
        return str(pr.call_args.args[0])

    def test_split_gate_on_a_retired_stack_with_the_branch_gone_names_the_restore_command(self):
        with mock.patch.object(SL, "run_info", return_value=("completed", "failure", A, "u")), \
                mock.patch.object(SL, "rerun_run") as rr:
            msg = self.die_msg(lambda: SL.split_gate(self.retired()))
        rr.assert_not_called()
        self.assertIn(f"restore: git push origin {B}:refs/heads/stack/20261213-1400", msg)
        self.assertIn("re-running the stack run", msg)

    def test_chained_build_on_a_retired_parent_names_the_restore_command(self):
        with mock.patch.object(SL, "load", return_value=self.retired()):
            msg = self.die_msg(lambda: SL.chained_base("20261213-1400"))
        self.assertIn(f"restore: git push origin {B}:refs/heads/stack/20261213-1400", msg)

    def test_a_retired_stack_whose_branch_exists_or_an_unretired_one_is_not_blocked(self):
        self.remote["stack/20261213-1400"] = B
        self.assertIsNone(SL.need_branch(self.retired(), "x"))
        self.remote.clear()
        self.assertIsNone(SL.need_branch(stack(), "x"))

    def test_an_unreadable_remote_is_left_to_the_callers_own_git_call(self):
        self.ls_rc = (1, "", "boom")
        self.assertIsNone(SL.need_branch(self.retired(), "x"))


class CallSites(unittest.TestCase):
    def setUp(self):
        _sandbox.fake_ledger(self, SL, files=True)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(SL, "STATE", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def status(self, st, run):
        with mock.patch.object(SL, "load", return_value=st), mock.patch.object(SL, "run_info", return_value=run), \
                mock.patch.object(SL, "failing_jobs", return_value=[]), mock.patch.object(SL, "red_hints"), \
                mock.patch.object(SL, "run_ended_at", return_value=1.0), \
                mock.patch.object(SL, "retire_branches", return_value=["stack/x: boom"]) as rb, \
                mock.patch("builtins.print") as pr:
            SL.cmd_status(st["id"])
        return rb, pr

    def test_status_of_a_red_stack_with_its_rerun_spent_reaches_the_retire_helper(self):
        st = stack(rerun=True, partial_verdict=REFUSED)
        rb, pr = self.status(st, ("completed", "failure", A, "u"))
        rb.assert_called_once_with(st, {st["branch"]: A}, "run concluded failure")
        pr.assert_any_call("WARNING: stack/x: boom", file=SL.sys.stderr)

    def test_status_of_an_abandoned_red_stack_past_the_grace_period_retires_it(self):
        st = stack(partial_verdict=REFUSED)                 # run_ended_at is epoch 1: far past any grace period
        rb, _ = self.status(st, ("completed", "failure", A, "u"))
        rb.assert_called_once_with(st, {st["branch"]: A}, "run concluded failure")

    def test_status_of_a_red_stack_awaiting_its_rerun_inside_the_grace_period_does_not(self):
        with mock.patch.object(SL, "run_ended_at", return_value=SL.time.time()):
            rb, _ = self.status_noended(stack())
        rb.assert_not_called()

    def status_noended(self, st):
        with mock.patch.object(SL, "load", return_value=st), \
                mock.patch.object(SL, "run_info", return_value=("completed", "failure", A, "u")), \
                mock.patch.object(SL, "failing_jobs", return_value=[]), mock.patch.object(SL, "red_hints"), \
                mock.patch.object(SL, "retire_branches", return_value=[]) as rb, mock.patch("builtins.print") as pr:
            SL.cmd_status(st["id"])
        return rb, pr

    def test_status_skips_retirement_with_a_warning_while_the_stack_lock_is_held(self):
        st = stack(rerun=True, partial_verdict=REFUSED)
        held = open(Path(self.tmp.name) / ".lock", "w")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rb, pr = self.status(st, ("completed", "failure", A, "u"))
        rb.assert_not_called()
        pr.assert_any_call("WARNING: retire skipped: stack lock held (build/land/split running)", file=SL.sys.stderr)
        self.assertTrue(any(str(c.args[0]).startswith("stack ") for c in pr.call_args_list if c.args))  # report printed

    def test_status_does_not_take_the_lock_for_a_green_or_running_stack(self):
        for run in (("completed", "success", A, "u"), ("in_progress", "", A, "u")):
            held = open(Path(self.tmp.name) / ".lock", "w")
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _, pr = self.status(stack(rerun=True, partial_verdict=REFUSED), run)
            held.close()
            self.assertNotIn(mock.call("WARNING: retire skipped: stack lock held (build/land/split running)",
                                       file=SL.sys.stderr), pr.call_args_list)

    def test_a_second_build_while_the_lock_is_held_dies_with_a_named_message_and_no_traceback(self):
        held = open(Path(self.tmp.name) / ".lock", "w")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for argv in (["--build", "1"], ["--land", "x"], ["--split", "x"]):
            with mock.patch.object(SL.sys, "argv", ["stack-land", *argv]), mock.patch("builtins.print") as pr, \
                    self.assertRaises(SystemExit) as cm:
                SL.main()
            self.assertEqual(cm.exception.code, SL.INFRA_RC)     # a held lock is retryable, never a verdict (#275)
            pr.assert_called_once_with("stack lock held by another build/land/split; retry when it finishes",
                                       file=SL.sys.stderr)

    def half_retired(self):
        return stack(run_id=None, retired={"reason": "pre-check failed", "tips": {"stack/20261213-1400": A},
                                           "gone": [], "done": False})

    def test_status_of_a_precheck_failed_half_retired_stack_retries_the_retire_then_keeps_the_die(self):
        st = self.half_retired()
        with mock.patch.object(SL, "load", return_value=st), mock.patch("builtins.print"), \
                mock.patch.object(SL, "retire_branches", return_value=[]) as rb, self.assertRaises(SystemExit):
            SL.cmd_status(st["id"])
        rb.assert_called_once_with(st, {"stack/20261213-1400": A}, "pre-check failed")

    def test_status_of_a_precheck_failed_stack_with_the_lock_held_skips_with_the_warning(self):
        st = self.half_retired()
        held = open(Path(self.tmp.name) / ".lock", "w")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with mock.patch.object(SL, "load", return_value=st), mock.patch("builtins.print") as pr, \
                mock.patch.object(SL, "retire_branches") as rb, self.assertRaises(SystemExit):
            SL.cmd_status(st["id"])
        rb.assert_not_called()
        pr.assert_any_call("WARNING: retire skipped: stack lock held (build/land/split running)", file=SL.sys.stderr)

    def test_status_decides_on_the_run_read_under_the_lock_not_the_one_before(self):
        st = stack(rerun=True, partial_verdict=REFUSED)
        reads = [("completed", "failure", A, "u"), ("in_progress", "", A, "u")]   # a re-run started in between
        with mock.patch.object(SL, "load", return_value=st), mock.patch.object(SL, "run_info", side_effect=reads), \
                mock.patch.object(SL, "failing_jobs", return_value=[]), mock.patch.object(SL, "red_hints"), \
                mock.patch.object(SL, "retire_branches") as rb, mock.patch("builtins.print"):
            SL.cmd_status(st["id"])
        rb.assert_not_called()

    def test_precheck_failure_warning_names_the_retry_command(self):
        st = stack("20261213-1500", run_id=None, base=B, ours=False)
        st["prs"] = [{"pr": 1, "head": "h", "merge_sha": A, "tree": B}]
        with mock.patch.object(SL, "gate_precheck", return_value=False), \
                mock.patch.object(SL, "dispatch_metadata", return_value=[]), mock.patch.object(SL, "git"), \
                mock.patch.object(SL, "save"), mock.patch.object(SL, "STATE", Path(self.tmp.name)), \
                mock.patch.object(SL, "retire_branches", return_value=["stack/x: boom"]), \
                mock.patch("builtins.print") as pr, self.assertRaises(SystemExit):
            SL.finish_build(st, False)
        pr.assert_any_call("WARNING: 20261213-1500: retry: stack-land --split 20261213-1500 --cleanup",
                           file=SL.sys.stderr)

    def test_precheck_failure_in_finish_build_retires_the_pushed_branch(self):
        st = stack("20261213-1500", run_id=None, base=B, ours=False)
        st["prs"] = [{"pr": 1, "head": "h", "merge_sha": A, "tree": B}]
        with mock.patch.object(SL, "gate_precheck", return_value=False), \
                mock.patch.object(SL, "dispatch_metadata", return_value=[]), mock.patch.object(SL, "git"), \
                mock.patch.object(SL, "save"), mock.patch.object(SL, "STATE", Path(tempfile.gettempdir())), \
                mock.patch.object(SL, "retire_branches", return_value=[]) as rb, \
                mock.patch("builtins.print"), self.assertRaises(SystemExit):
            SL.finish_build(st, False)
        rb.assert_called_once_with(st, {st["branch"]: A}, "pre-check failed, never dispatched")

    def finish(self, precheck, bad=()):
        st = stack("20261213-1500", run_id=None, base=B, ours=False)
        st["prs"] = [{"pr": 1, "head": "h", "merge_sha": A, "tree": B}]
        calls = []
        rec = lambda name, ret: mock.Mock(side_effect=lambda *a, **k: calls.append(name) or ret)
        with mock.patch.object(SL, "gate_precheck", rec("precheck", precheck)), \
                mock.patch.object(SL, "dispatch_metadata", rec("metadata", list(bad))), \
                mock.patch.object(SL, "dispatch_stack", rec("stack", 9)), mock.patch.object(SL, "git"), \
                mock.patch.object(SL, "save"), mock.patch.object(SL, "STATE", Path(tempfile.gettempdir())), \
                mock.patch.object(SL, "retire_branches", return_value=[]) as rb, \
                mock.patch.object(SL, "supersede_older", return_value=[]), \
                mock.patch("builtins.print"):
            try:
                SL.finish_build(st, False)
            except SystemExit:
                pass
        return calls, rb

    def test_order_is_precheck_then_metadata_then_stack_dispatch(self):
        calls, rb = self.finish(True)
        self.assertEqual(calls, ["precheck", "metadata", "stack"])
        rb.assert_not_called()

    def test_a_refused_precheck_dispatches_nothing(self):
        calls, rb = self.finish(False)
        self.assertEqual(calls, ["precheck"])

    def test_a_failed_metadata_dispatch_retires_the_branch_and_never_dispatches_the_stack(self):
        calls, rb = self.finish(True, bad=["#1 boom"])
        self.assertEqual(calls, ["precheck", "metadata"])
        self.assertEqual(rb.call_args[0][2], SL.METADATA_RETIRE_REASON)

    def test_dry_run_still_dispatches_metadata_dry_and_pushes_nothing(self):
        st = stack("20261213-1500", run_id=None, base=B, ours=False)
        st["prs"] = [{"pr": 1, "head": "h", "merge_sha": A, "tree": B}]
        with mock.patch.object(SL, "dispatch_metadata", return_value=[]) as dm, mock.patch.object(SL, "git") as g, \
                mock.patch.object(SL, "gate_precheck") as gp, mock.patch("builtins.print"):
            self.assertEqual(SL.finish_build(st, True), 0)
        dm.assert_called_once_with([(1, "h")], True)
        g.assert_not_called()
        gp.assert_not_called()

    def test_without_a_precheck_the_order_is_push_then_metadata_then_stack(self):
        st = stack("20261213-1500", run_id=None, base=B, ours=False)
        st["prs"] = [{"pr": 1, "head": "h", "merge_sha": A, "tree": B}]
        calls = []
        with mock.patch.object(SL, "git", side_effect=lambda *a, **k: calls.append(a[0])), \
                mock.patch.object(SL, "dispatch_metadata",
                                  side_effect=lambda *a, **k: calls.append("metadata") or []), \
                mock.patch.object(SL, "dispatch_stack", side_effect=lambda *a, **k: calls.append("stack") or 9), \
                mock.patch.object(SL, "save"), mock.patch.object(SL, "supersede_older", return_value=[]), \
                mock.patch.object(SL, "member_files", return_value={1: set()}), \
                mock.patch.object(SL, "STATE", Path(tempfile.gettempdir())), mock.patch("builtins.print"):
            SL.finish_build(st, False)
        self.assertEqual(calls, ["push", "metadata", "stack"])

    def test_a_metadata_failure_names_what_was_already_dispatched_and_labelled(self):
        st = stack("20261213-1500", run_id=None, base=B, ours=False)
        st["prs"] = [{"pr": 1, "head": "h", "merge_sha": A, "tree": B}]

        def partial(prs, dry, done=None):
            done += ["#1 labelled `land-next`", "#1 no-commit-trailers.yml"]
            return ["#1 pr-blocking-findings.yml dispatch failed"]
        with mock.patch.object(SL, "gate_precheck", return_value=True), mock.patch.object(SL, "git"), \
                mock.patch.object(SL, "dispatch_metadata", side_effect=partial), mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "retire_branches", return_value=[]), \
                mock.patch.object(SL, "STATE", Path(tempfile.gettempdir())), mock.patch("builtins.print"), \
                mock.patch.object(SL, "die", side_effect=SystemExit(3)) as die:
            with self.assertRaises(SystemExit):
                SL.finish_build(st, False)
        msg = die.call_args[0][0]
        self.assertIn("#1 labelled `land-next`", msg)
        self.assertIn("#1 no-commit-trailers.yml", msg)

    def test_the_dispatched_line_prints_even_when_a_superseded_stack_is_corrupt(self):
        st = stack("20261213-1500", run_id=None, base=B, ours=False)
        st["prs"] = [{"pr": 1, "head": "h", "merge_sha": A, "tree": B}]
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "20261213-1000.json").write_text("{not json", encoding="utf-8")
            with mock.patch.object(SL, "gate_precheck", return_value=True), \
                    mock.patch.object(SL, "dispatch_metadata", return_value=[]), mock.patch.object(SL, "git"), \
                    mock.patch.object(SL, "save"), mock.patch.object(SL, "STATE", Path(d)), \
                    mock.patch.object(SL, "dispatch_stack", return_value=9), mock.patch("builtins.print") as pr:
                self.assertEqual(SL.finish_build(st, False), 0)
        out = [str(c.args[0]) for c in pr.call_args_list if c.args]
        self.assertTrue(any("pushed and dispatched; run 9" in o for o in out))
        self.assertTrue(any(o.startswith("WARNING: 20261213-1000: not superseded") for o in out))


GHOST_TEXT = "has not been queued yet"


class GhostRun(unittest.TestCase):                                  # #266
    ST = {"id": "g1", "run_id": 77, "branch": "stack/g1", "tip": "t", "prs": [], "landed": []}

    def setUp(self):
        self.calls, self.retired = [], []
        self.made, self.jobs, self.status = "2020-01-01T00:00:00Z", "0", "completed"
        self.cancel_says, self.force_says = "Cannot cancel a workflow run that is completed", GHOST_TEXT
        saved = {k: getattr(SL, k) for k in ("gh_api", "load", "save", "retire_stack", "stack_tips", "warn_out",
                                              "retire_under_lock")}
        self.addCleanup(lambda: [setattr(SL, k, v) for k, v in saved.items()])
        SL.gh_api = self.gh_api
        SL.load, SL.save, SL.stack_tips, SL.warn_out = lambda sid: dict(self.ST), lambda st: None, lambda st: {}, print
        SL.retire_stack = lambda st, tips, why: self.retired.append((why, st.get("ghost_run"))) or []
        SL.retire_under_lock = lambda fn: fn()

    def gh_api(self, path, *a):
        self.calls.append((path, a))
        if path.endswith("/cancel"):
            return 1, "", self.cancel_says
        if path.endswith("/force-cancel"):
            return 1, "", self.force_says
        if "--jq" in a and a[-1] == ".status":
            return 0, self.status, ""
        return (0, self.jobs, "") if "/jobs" in path else (0, self.made, "")

    def test_a_queued_run_with_no_jobs_past_the_threshold_is_a_ghost_and_retires_its_stack(self):
        self.assertTrue(SL.run_is_ghost(self.ST, "queued"))
        with mock.patch("builtins.print") as pr:
            SL.retire_ghost("g1")
        self.assertEqual(self.retired, [("ghost run 77", 77)])
        verbs = [c[0].rsplit("/", 1)[1] for c in self.calls if c[0].endswith("cancel")]
        self.assertEqual(verbs, ["cancel", "force-cancel"])
        said = " ".join(str(c.args[0]) for c in pr.call_args_list)
        self.assertIn("Cannot cancel", said)
        self.assertIn("has not been queued yet", said)

    def test_a_ghost_whose_cancels_fail_and_that_is_still_queued_keeps_its_stack(self):
        self.cancel_says = self.force_says = "HTTP 502"
        self.status = "queued"
        with mock.patch("builtins.print"), mock.patch("sys.stderr"):
            SL.retire_ghost("g1")
        self.assertEqual(self.retired, [])

    def test_a_ghost_that_reads_back_completed_retires_even_with_other_cancel_text(self):
        self.cancel_says = self.force_says = "HTTP 409"
        with mock.patch("builtins.print"):
            SL.retire_ghost("g1")
        self.assertEqual(self.retired, [("ghost run 77", 77)])

    def test_a_young_run_is_untouched(self):
        self.made = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.assertFalse(SL.run_is_ghost(self.ST, "queued"))

    def test_a_run_with_jobs_or_not_queued_is_untouched(self):
        self.jobs = "3"
        self.assertFalse(SL.run_is_ghost(self.ST, "queued"))
        self.jobs = "0"
        self.assertFalse(SL.run_is_ghost(self.ST, "in_progress"))
