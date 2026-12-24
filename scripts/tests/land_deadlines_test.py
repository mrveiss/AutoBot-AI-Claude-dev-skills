"""#185 / #186: one bounded runner, per-step deadlines in --land, ordered progress lines, a detached conflict scan and a
leased branch delete. Behavioural: real child processes for the runner and the scan, a real bash run of conflict-scan
against a local origin; gh and the stack state are faked."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, os, shutil, signal, subprocess, tempfile, time, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


PC = load("pr_coordinator_dl", "pr-coordinator")
SL = load("stack_land_dl", "stack-land")
REAL = {k: getattr(SL, k) for k in ("ensure_scratch", "check_pr", "git")}
GQL_NO_THREADS = '{"data":{"repository":{"pullRequest":{"reviewThreads":{"nodes":[]}}}}}'


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_for(path, secs=10):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if path.exists() and path.read_text(encoding="utf-8").strip():
            return path.read_text(encoding="utf-8").strip()
        time.sleep(0.05)
    raise AssertionError(f"{path} never written")


class Runner(unittest.TestCase):
    """pr-coordinator.sh_rc(timeout=): the one runner for every bounded call."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_a_timeout_kills_the_whole_process_group_and_leaves_no_orphan(self):
        pidfile = Path(self.tmp.name) / "grandchild.pid"
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            PC.sh_rc("sh", "-c", f"sleep 300 & echo $! > {pidfile}; wait", timeout=1)
        self.assertLess(time.monotonic() - started, 30)
        pid = int(wait_for(pidfile))
        end = time.monotonic() + 5
        while alive(pid) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(alive(pid), "the grandchild survived the group kill")

    def test_a_call_inside_its_deadline_returns_like_an_unbounded_one(self):
        self.assertEqual(PC.sh_rc("sh", "-c", "echo out; echo err >&2; exit 3", timeout=20), (3, "out", "err"))
        self.assertEqual(PC.sh_rc("sh", "-c", "echo out"), (0, "out", ""))

    def test_every_git_call_runs_without_a_credential_prompt(self):
        for kw in ({}, {"timeout": 20}):
            rc, out, _ = PC.sh_rc("git", "-c", "alias.p=!echo prompt=$GIT_TERMINAL_PROMPT", "p", **kw)
            self.assertEqual((rc, out), (0, "prompt=0"))

    def test_the_read_budget_is_still_checked_for_a_bounded_call(self):
        saved = PC.READ_DEADLINE[0]
        self.addCleanup(PC.READ_DEADLINE.__setitem__, 0, saved)
        PC.READ_DEADLINE[0] = time.monotonic() - 1
        with self.assertRaises(PC.ReadBudgetSpent):
            PC.sh_rc("true", timeout=5)

    def test_a_grandchild_that_left_the_group_cannot_hang_the_kill_and_partial_output_is_kept(self):
        started = time.monotonic()
        with mock.patch.object(PC, "KILL_DRAIN", 1), self.assertRaises(subprocess.TimeoutExpired) as cm:
            PC.sh_rc("sh", "-c", "echo partial; setsid sleep 20 & sleep 300", timeout=1)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(cm.exception.output.strip(), "partial")

    def test_step_deadline_bounds_sh_rc_and_sh_and_is_restored(self):
        with PC.step_deadline(1):
            with self.assertRaises(subprocess.TimeoutExpired):
                PC.sh_rc("sleep", "300")
            with self.assertRaises(subprocess.TimeoutExpired):
                PC.sh("sleep", "300")
        self.assertIsNone(PC.STEP_TIMEOUT[0])
        self.assertEqual(PC.sh_rc("true"), (0, "", ""))

    def test_gql_passes_its_timeout_to_the_one_runner(self):
        with mock.patch.object(PC, "run_bounded", return_value=(0, '{"data": {"x": 1}}', "")) as rb:
            self.assertEqual(PC.gql("query{x}", timeout=7), {"x": 1})
        self.assertEqual(rb.call_args.args[1], 7)

    def test_a_timeout_in_the_clean_merge_carry_is_raised_not_read_as_no_approve(self):
        with mock.patch.object(PC, "sh_rc", side_effect=subprocess.TimeoutExpired(["gh", "api"], 5)):
            with self.assertRaises(subprocess.TimeoutExpired):
                PC._clean_merge_carry("a" * 40, "b" * 40, 1)
        with mock.patch.object(PC, "sh_rc", side_effect=ValueError("boom")), mock.patch.object(PC, "_plog"):
            self.assertEqual(PC._clean_merge_carry("a" * 40, "b" * 40, 1), "")   # other errors still fail closed

    def test_the_ledger_connection_gets_socket_timeouts_from_a_constant(self):
        client = mock.Mock()
        client.connection_pool.connection_kwargs = {}
        saved = list(PC._REDIS)
        self.addCleanup(PC._REDIS.__setitem__, slice(None), saved)
        PC._REDIS[:] = []
        with mock.patch.object(PC, "ledger_mod", return_value=mock.Mock(conn=lambda: client)):
            self.assertIs(PC._redis(), client)
            self.assertIs(PC.ledger_client(), client)             # the one helper both paths use
        t = PC.LEDGER_SOCKET_TIMEOUT
        self.assertEqual(client.connection_pool.connection_kwargs, {"socket_timeout": t, "socket_connect_timeout": t})
        self.assertEqual(client.connection_pool.disconnect.call_count, 2)
        with mock.patch.dict(os.environ, {"PR_COORDINATOR_LEDGER_SOCKET_TIMEOUT": "3"}):
            self.assertEqual(load("pr_coordinator_dl_env", "pr-coordinator").LEDGER_SOCKET_TIMEOUT, 3.0)

    def test_the_ticks_own_client_is_built_by_the_same_helper(self):
        class Stop(Exception):
            pass
        with mock.patch.object(PC, "tick_clock_start"), mock.patch.object(PC, "ledger_client", side_effect=Stop):
            with self.assertRaises(Stop):
                PC.main()

    def test_a_gh_call_is_still_counted(self):
        before = PC.API_CALLS["n"]
        with mock.patch.object(PC, "run_bounded", return_value=(0, "", "")):
            PC.sh_rc("gh", "api", "x", timeout=5)
        self.assertEqual(PC.API_CALLS["n"], before + 1)


class FakePC:
    """Stands in for the pr-coordinator module: records calls, raises TimeoutExpired for a command containing a
    marker in `hang`."""
    def __init__(self, test):
        self.t = test

    def step_deadline(self, secs):
        return contextlib.nullcontext()

    def sh_rc(self, *a, **kw):
        self.t.calls.append((a, kw))
        if any(m in " ".join(a) for m in self.t.hang):
            if a[:3] == ("gh", "pr", "merge") and int(a[3]) in self.t.merge_lands:
                self.t.really_merged.add(int(a[3]))              # the merge call timed out AFTER GitHub merged it
            raise subprocess.TimeoutExpired(list(a), kw.get("timeout"))
        if a[:3] == ("gh", "pr", "view") and "state,headRefOid" in a:
            n = int(a[3])
            return (0, f"MERGED h{n}" if n in self.t.really_merged else f"OPEN h{n}", "")
        if "mergeCommit" in a:
            return (0, self.t.merge_commit, "") if self.t.merge_commit else (1, "", "no")
        return (0, "ok", "")


class LandBase(unittest.TestCase):
    def setUp(self):
        _sandbox.fake_ledger(self, SL)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "scripts").mkdir()
        self.scan_stub("exit 0")
        self.calls, self.hang, self.push = [], set(), (0, "", "")
        self.really_merged, self.merge_lands, self.merge_commit, self.tree = set(), set(), "mc123", "treeX"
        for name in ("MERGE_REREAD_BACKOFF", "TIP_READ_PAUSE"):
            p = mock.patch.object(SL, name, 0)
            p.start()
            self.addCleanup(p.stop)
        self.st = {"id": "s1", "branch": "stack/s1", "tip": "tiptip", "tip_tree": "treeX", "base": "base",
                   "prs": [{"pr": n, "head": f"h{n}", "tree": "treeX"} for n in (1, 2)], "landed": []}
        patches = {"load": lambda sid: self.st, "ensure_scratch": lambda: None, "live_main": lambda: "base",
                   "run_info": lambda st: ("completed", "success", "tiptip", ""), "save": lambda st: None,
                   "pr_facts": lambda n: {"headRefOid": f"h{n}", "labels": [{"name": "land-next"}]},
                   "check_pr": lambda n, f=None, metadata=False: [], "git": self.fake_git,
                   "satellite_problem": lambda st, excuse=None: (None, "", False),   # the satellite gate (#253) has its own tests
                   "_PC": [FakePC(self)], "STATE": self.root, "S": self.root / "scripts",
                   "SCAN_LOGS": self.root / "conflict-scan", "SCAN_SCRATCH": self.root / "scan",
                   "MAIN_CHECKOUT": self.root / "main"}
        for k, v in patches.items():
            p = mock.patch.object(SL, k, v)
            p.start()
            self.addCleanup(p.stop)

    def scan_stub(self, body):
        stub = self.root / "scripts" / "conflict-scan"
        stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        stub.chmod(0o755)

    def fake_git(self, *a, **k):
        self.calls.append((("git",) + a, k))
        if a[0] in self.hang:
            raise subprocess.TimeoutExpired(["git", *a], k.get("timeout"))
        return self.push if a[0] == "push" else (0, self.tree, "")

    def land(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = SL.cmd_land("s1")
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def pushes(self):
        return [a for a, _ in self.calls if a[:2] == ("git", "push")]


class CleanupDeadlines(LandBase):
    def test_a_cleanup_timeout_is_a_named_warning_and_rc_stays_zero(self):
        self.hang = {"unhold ci-slot:1", "push"}
        rc, out, _ = self.land()
        self.assertEqual(rc, 0)
        self.assertEqual(self.st["landed"], [1, 2])
        self.assertIn("WARNING: cleanup step timed out", out)
        self.assertIn("unhold ci-slot:1", out)
        self.assertIn("git push --delete stack/s1", out)
        self.assertIn("unheld #2", out)                         # a later step still ran after the timeout
        self.assertIn("scan started", out)

    def test_every_cleanup_subprocess_carries_a_deadline(self):
        self.land()
        names = ("fetch", "rev-parse", "unhold", "push")
        for call, kw in self.calls:
            if any(n in " ".join(call) for n in names) or call[:3] == ("gh", "pr", "merge"):
                self.assertIsNotNone(kw.get("timeout"), call)
        self.assertEqual({kw["timeout"] for c, kw in self.calls if "unhold" in c}, {SL.UNHOLD_STEP_TIMEOUT})
        self.assertEqual({kw["timeout"] for c, kw in self.calls if c[:2] == ("git", "push")}, {SL.PUSH_STEP_TIMEOUT})

    def test_a_timeout_before_any_merge_is_a_named_die_and_nothing_merged(self):
        self.hang = {"--findings-gate"}
        rc, _, err = self.land()
        self.assertEqual(rc, SL.INFRA_RC)       # a timed-out read decided nothing about the stack: retryable (#275)
        self.assertIn("refused by gate step-timeout", err)
        self.assertIn("nothing merged", err)
        self.assertFalse([a for a, _ in self.calls if a[:3] == ("gh", "pr", "merge")])

    def test_a_merge_call_that_times_out_is_refused_by_name_and_not_recorded(self):
        self.hang = {"pr merge"}
        rc, out, _ = self.land()
        self.assertEqual(rc, 1)
        self.assertEqual(self.st["landed"], [])
        self.assertIn("refused by gate merge", out)
        self.assertIn("timed out after", out)

    def test_the_deadlines_come_from_the_environment(self):
        env = {"STACK_LAND_GIT_TIMEOUT": "3", "STACK_LAND_PUSH_TIMEOUT": "4", "STACK_LAND_UNHOLD_TIMEOUT": "5",
               "STACK_LAND_GH_TIMEOUT": "6"}
        with mock.patch.dict(os.environ, env):
            mod = load("stack_land_dl_env", "stack-land")
        self.assertEqual((mod.GIT_STEP_TIMEOUT, mod.PUSH_STEP_TIMEOUT, mod.UNHOLD_STEP_TIMEOUT, mod.GH_STEP_TIMEOUT),
                         (3.0, 4.0, 5.0, 6.0))


class Progress(LandBase):
    def test_progress_lines_appear_in_step_order(self):
        rc, out, _ = self.land()
        self.assertEqual(rc, 0)
        marks = ["merged #1 (", "merged #2 (", "unheld #1", "unheld #2", "branch deleted", "scan started",
                 "LANDED: [1, 2]"]
        at = [out.find(m) for m in marks]
        self.assertNotIn(-1, at, out)
        self.assertEqual(at, sorted(at))

    def test_an_already_gone_branch_is_a_noop_with_its_own_line(self):
        self.push = (1, "", "error: unable to delete 'stack/s1': remote ref does not exist")
        rc, out, _ = self.land()
        self.assertEqual(rc, 0)
        self.assertIn("branch already gone", out)
        self.assertNotIn("branch deleted", out)

    def test_main_makes_stdout_line_buffered(self):
        with mock.patch.object(SL.sys, "stdout") as so, mock.patch.object(SL, "build_parser") as bp:
            bp.return_value.parse_args.return_value = mock.Mock(plan=0, build=0, status=0, land=0, split=0,
                                                                precheck_only=0, precheck_targeted=0)
            bp.return_value.error.side_effect = SystemExit(2)
            with self.assertRaises(SystemExit):
                SL.main()
        so.reconfigure.assert_called_once_with(line_buffering=True)


class LeasedDelete(LandBase):
    def test_the_stack_branch_is_deleted_leased_on_the_recorded_tip(self):
        self.land()
        self.assertEqual(self.pushes(), [("git", "push", "origin", "--force-with-lease=refs/heads/stack/s1:tiptip",
                                          "--delete", "stack/s1")])

    def test_a_moved_ref_is_left_alone_with_a_named_warning(self):
        self.push = (1, "", "! [rejected] stack/s1 (stale info)")
        rc, out, _ = self.land()
        self.assertEqual(rc, 1)
        self.assertIn("git push --delete stack/s1: moved since the check (lease rejected), left alone", out)
        self.assertNotIn("branch deleted", out)

    def test_delete_branches_keeps_its_contract(self):
        self.push = (1, "", "remote ref does not exist")
        self.assertEqual(SL.delete_branches(["a"], {"a": "t"}), [])
        self.push = (1, "", "stale info")
        moved = ["a: moved since the check (lease rejected), left alone"]
        self.assertEqual(SL.delete_branches(["a"], {"a": "t"}), moved)
        self.push = (1, "", "denied")
        self.assertEqual(SL.delete_branches(["a"]), ["a: denied"])


class DetachedScan(LandBase):
    def test_the_scan_is_detached_the_lock_is_free_and_the_land_rc_is_untouched(self):
        pidfile, envfile = self.root / "scan.pid", self.root / "scan.env"
        self.scan_stub(f'echo $$ > {pidfile}\necho "$CONFLICT_SCAN_SCRATCH" > {envfile}\nsleep 300')
        lock = SL.try_lock()
        self.assertIsNotNone(lock)
        started = time.monotonic()
        slow = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            SL.start_scan(self.st, slow)
        self.assertLess(time.monotonic() - started, 5)           # did not wait for the 300 s scan
        pid = int(wait_for(pidfile))
        self.addCleanup(lambda: alive(pid) and os.killpg(pid, signal.SIGKILL))
        self.assertEqual(slow, [])
        self.assertNotEqual(os.getsid(pid), os.getsid(0))        # its own session
        self.assertEqual(wait_for(envfile), str(self.root / "scan"))   # its own scratch repo, not a checkout
        logs = list((self.root / "conflict-scan").glob("*-s1.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn(str(logs[0]), out.getvalue())
        lock.close()
        again = SL.try_lock()
        self.assertIsNotNone(again, "the detached scan inherited the stack lock")
        again.close()

    def test_a_failing_scan_never_changes_the_land_rc(self):
        self.scan_stub("echo CONFLICT '#9' ; exit 7")
        rc, out, _ = self.land()
        self.assertEqual(rc, 0)
        self.assertIn("scan started", out)
        log = next((self.root / "conflict-scan").glob("*-s1.log"))
        self.assertEqual(wait_for(log).splitlines(), ["CONFLICT #9"])   # its CONFLICT lines land in its own log

    def test_a_scan_that_cannot_start_is_a_named_note_not_a_failure(self):
        slow = []
        with mock.patch.object(SL.subprocess, "Popen", side_effect=OSError("no nice")):
            SL.start_scan(self.st, slow)
        self.assertEqual(slow, ["conflict-scan not started: no nice"])


class GateBounds(LandBase):
    """#185: the PRE-merge gates (admission, review, threads, proof-check, scratch clone, chained base) are bounded too:
    the real pr-coordinator runs, its unbounded subprocess path is made to fail, and every call is recorded."""
    def test_every_subprocess_of_the_pre_merge_gates_carries_a_timeout(self):
        recorded = []

        def run_bounded(cmd, timeout):
            recorded.append((tuple(cmd), timeout))
            if "clone" in cmd:                    # a real clone creates its target; the tool renames it into place
                Path(cmd[-1]).mkdir(parents=True)
            return (0, GQL_NO_THREADS if "graphql" in cmd else "", "")
        redis = mock.Mock()
        redis.exists.return_value = 0
        redis.hgetall.return_value = {"review_verdict": "approve", "review_sha": "h"}
        facts = lambda n: {"state": "OPEN", "isDraft": False, "baseRefName": "main", "mergeable": "MERGEABLE",
                           "headRefOid": f"h{n}", "labels": []}
        patches = (mock.patch.object(PC, "run_bounded", run_bounded), mock.patch.object(PC, "_redis", lambda: redis),
                   mock.patch.object(PC.subprocess, "run", side_effect=AssertionError("unbounded subprocess")),
                   mock.patch.object(PC, "run_unbounded", side_effect=AssertionError("unbounded call")),
                   mock.patch.object(PC, "PER_PR_CI", False), mock.patch.object(SL, "_PC", [PC]),
                   mock.patch.object(SL, "SCRATCH", self.root / "scratch"), mock.patch.object(SL, "pr_facts", facts),
                   mock.patch.object(SL, "metadata_problems", lambda head: []),
                   mock.patch.object(SL, "ensure_scratch", REAL["ensure_scratch"]),
                   mock.patch.object(SL, "check_pr", REAL["check_pr"]), mock.patch.object(SL, "git", REAL["git"]))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        red, had = SL.land_gates(self.st)
        with PC.step_deadline(SL.GH_STEP_TIMEOUT):
            SL.chained_base_reached({"parent": "p", "base_tree": "bt"}, "x")
            SL.check_rows("h1")
        self.assertEqual((red, had), (None, []))
        seen = " ".join(" ".join(c) for c, _ in recorded)
        for part in ("clone", "get-url", "--proof-check", "graphql", "--findings-gate", "rev-parse", "check-runs"):
            self.assertIn(part, seen)
        self.assertEqual([c for c, t in recorded if t is None], [])


class Reconcile(LandBase):
    def test_a_merge_that_timed_out_but_merged_is_recorded_after_a_bounded_reread(self):
        self.hang, self.merge_lands = {"pr merge"}, {1}
        rc, out, _ = self.land()
        self.assertEqual(self.st["landed"], [1])                 # #1 merged behind the timeout; #2 really did not
        self.assertIn("merged #1 (", out)
        self.assertIn("refused by gate merge", out)
        self.assertIn("check #2 on GitHub", out)
        self.assertEqual(len([a for a, _ in self.calls if a[:3] == ("gh", "pr", "view") and a[3] == "2"]),
                         SL.MERGE_REREAD_TRIES + 1)              # the retry is bounded; +1 is restore_labels' look
        self.assertEqual(rc, 1)

    def test_a_merge_that_really_failed_is_still_refused(self):
        self.hang = {"pr merge"}
        rc, out, _ = self.land()
        self.assertEqual((rc, self.st["landed"]), (1, []))
        self.assertIn("refused by gate merge", out)

    def test_resume_records_a_merged_pr_instead_of_dying_main_moved(self):
        self.really_merged = {1}
        rc, out, _ = self.land()
        self.assertEqual((rc, self.st["landed"]), (0, [1, 2]))
        self.assertIn("reconciled: merged [1]", out)

    def test_resume_refuses_when_main_holds_a_tree_this_stack_did_not_build(self):
        self.really_merged, self.tree = {1}, "someone-elses"
        rc, _, err = self.land()
        self.assertEqual(rc, 1)
        self.assertIn("refused by gate resume-reconcile", err)
        self.assertEqual(self.st["landed"], [])

    def test_restore_labels_leaves_a_pr_that_is_merged_after_all(self):
        self.really_merged = {2}
        self.assertEqual(SL.restore_labels(self.st, [1, 2]), ([1], []))
        added = [a for a, _ in self.calls if a[:3] == ("gh", "pr", "edit") and "--add-label" in a]
        self.assertEqual([a[3] for a in added], ["1"])

    def test_main_after_merge_falls_back_to_the_merge_commit_when_live_main_times_out(self):
        def slow():
            raise subprocess.TimeoutExpired(["gh", "api"], 120)
        with mock.patch.object(SL, "live_main", slow):
            self.assertEqual(SL.main_after_merge(1), "mc123")

    def test_an_unreadable_main_tip_marks_expected_main_stale_and_resume_re_derives_it(self):
        self.merge_commit = ""
        with mock.patch.object(SL, "live_main", side_effect=subprocess.TimeoutExpired(["gh"], 1)):
            why = SL.merged_checks(self.st, self.st["prs"][0], 1)
        self.assertIn("re-run --land to reconcile", why)
        self.assertTrue(self.st["expected_main_stale"])
        self.st["landed"] = [1]
        SL.reconcile_merged(self.st)
        self.assertEqual((self.st["expected_main"], self.st["expected_main_stale"]), ("base", False))

    def test_an_empty_live_main_is_unreadable_not_stored_as_the_tip(self):
        with mock.patch.object(SL, "live_main", return_value=""):
            self.assertEqual(SL.main_after_merge(1), "mc123")      # falls back to the PR's merge commit
            self.merge_commit = ""
            why = SL.merged_checks(self.st, self.st["prs"][0], 1)
        self.assertIn("re-run --land to reconcile", why)
        self.assertTrue(self.st["expected_main_stale"])
        self.assertNotIn("expected_main", self.st)                 # "" was never written as the tip
        self.st["landed"] = [1]
        SL.reconcile_merged(self.st)
        self.assertEqual((self.st["expected_main"], self.st["expected_main_stale"]), ("base", False))

    def test_the_two_main_tip_reads_are_separated_by_the_env_backed_pause(self):
        reads = iter(["", "tip9"])
        with mock.patch.object(SL, "live_main", lambda: next(reads)), mock.patch.object(SL, "TIP_READ_PAUSE", 1.5), \
                mock.patch.object(SL.time, "sleep") as sleep:
            self.assertEqual(SL.main_after_merge(1), "tip9")
        sleep.assert_called_once_with(1.5)
        with mock.patch.dict(os.environ, {"STACK_LAND_TIP_READ_PAUSE": "4"}):
            self.assertEqual(load("stack_land_dl_pause", "stack-land").TIP_READ_PAUSE, 4.0)

    def test_an_unreadable_main_tip_at_preconditions_is_named_not_main_moved(self):
        with mock.patch.object(SL, "live_main", return_value=""):
            rc, _, err = self.land()
        self.assertEqual(rc, SL.INFRA_RC)
        self.assertIn("main tip unreadable; re-run --land", err)
        self.assertNotIn("main-moved", err)

    def test_a_timeout_after_the_merge_is_recorded_and_flags_the_resume(self):
        self.hang = {"fetch"}
        rc, out, _ = self.land()
        self.assertEqual(self.st["landed"], [1])
        self.assertTrue(self.st["expected_main_stale"])
        self.assertIn("re-run --land to reconcile", out)


class Entry(LandBase):
    def test_a_tree_check_timeout_still_unholds_and_scans_and_names_the_skipped_delete(self):
        slow, warn = [], []
        self.st["landed"] = [1, 2]
        with mock.patch.object(SL, "cleanup_main_tree", side_effect=subprocess.TimeoutExpired(["git", "fetch"], 60)):
            self.assertIsNone(SL.land_cleanup(self.st, warn, slow))
        self.assertEqual(warn, [])
        self.assertEqual(len([a for a, _ in self.calls if "unhold" in a]), 2)
        self.assertEqual(self.pushes(), [])                       # the branch is kept as evidence
        self.assertTrue(list((self.root / "conflict-scan").glob("*-s1.log")))
        self.assertTrue(any("cleanup tree check" in w for w in slow))
        skipped = [w for w in slow if "skipped" in w]
        self.assertEqual(len(skipped), 1)
        self.assertIn("git push --delete stack/s1", skipped[0])
        self.assertIn("re-run --land to retry cleanup", skipped[0])

    def test_gh_api_honours_the_remaining_deadline(self):
        with mock.patch.object(SL, "GIT_DEADLINE", time.monotonic() - 1):
            with self.assertRaises(subprocess.TimeoutExpired):
                SL.gh_api("repos/x")
        self.assertEqual(self.calls, [])
        with mock.patch.object(SL, "GIT_DEADLINE", time.monotonic() + 5):
            SL.gh_api("repos/x")
        self.assertLessEqual(self.calls[0][1]["timeout"], 5)
        self.calls.clear()
        SL.gh_api("repos/x")
        self.assertEqual(self.calls[0][1]["timeout"], SL.GH_STEP_TIMEOUT)

    def test_a_timeout_escaping_a_command_becomes_a_named_die(self):
        err = io.StringIO()
        with mock.patch.object(SL, "build_parser"), mock.patch.object(SL, "dispatch",
                side_effect=subprocess.TimeoutExpired(["gh", "api", "x"], 120)), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as cm:
                SL.main()
        self.assertEqual(cm.exception.code, SL.INFRA_RC)
        self.assertIn("stack-land: step timed out: gh api x timed out after 120s", err.getvalue())


class ConflictScanScript(unittest.TestCase):
    """The real bash script against a local origin: its own scratch repo, bounded calls, no prompt."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.script = self.root / "conflict-scan"
        shutil.copy(SCRIPTS / "conflict-scan", self.script)
        shutil.copy(SCRIPTS / "gh-pr-list-all.sh", self.root / "gh-pr-list-all.sh")   # sourced from beside the script
        self.stub(self.root / "ledger", "echo pr 5 owner-x")
        self.stub(self.bin / "gh", """echo '[{"number":5,"headRefName":"pr-branch"}]'""")
        self.origin = self.make_origin()
        self.decoy = self.root / "caller"
        self.git(self.decoy.parent, "init", "-q", str(self.decoy))
        self.env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "CONFLICT_SCAN_URL": str(self.origin),
                    "CONFLICT_SCAN_SCRATCH": str(self.root / "scratch" / "repo")}

    def stub(self, path, body):
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def git(self, cwd, *a):
        ident = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        return subprocess.run(["git", *ident, "-C", str(cwd), *a], check=True, capture_output=True, text=True).stdout

    def make_origin(self):
        work = self.root / "work"
        self.git(self.root, "init", "-q", "-b", "main", str(work))
        (work / "a.txt").write_text("base\n", encoding="utf-8")
        self.git(work, "add", "a.txt")
        self.git(work, "commit", "-qm", "base")
        self.git(work, "checkout", "-qb", "pr-branch")
        (work / "a.txt").write_text("pr side\n", encoding="utf-8")
        self.git(work, "commit", "-qam", "pr")
        self.git(work, "checkout", "-q", "main")
        (work / "a.txt").write_text("main side\n", encoding="utf-8")
        self.git(work, "commit", "-qam", "main moved")
        bare = self.root / "origin.git"
        self.git(self.root, "clone", "-q", "--bare", str(work), str(bare))
        return bare

    def run_scan(self, **extra):
        return subprocess.run(["bash", str(self.script)], cwd=self.decoy, env={**self.env, **extra},
                              capture_output=True, text=True, timeout=120)

    def test_a_conflicting_pr_is_listed_in_the_scratch_repo_and_the_callers_checkout_is_untouched(self):
        r = self.run_scan()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CONFLICT #5", r.stdout)
        self.assertIn("owner=owner-x pr-branch :: a.txt", r.stdout)
        self.assertIn("1 of 1 open PRs conflict with main", r.stdout)
        self.assertTrue((self.root / "scratch" / "repo" / ".git").exists())
        self.assertEqual(sorted(p.name for p in (self.decoy / ".git").iterdir() if p.name == "FETCH_HEAD"), [])
        self.assertEqual(self.git(self.decoy, "for-each-ref"), "")

    def test_a_hung_fetch_ends_in_a_named_failure_within_the_deadline_with_no_prompt(self):
        real = shutil.which("git")
        marker = self.root / "prompt.txt"
        self.stub(self.bin / "git", f'echo "$GIT_TERMINAL_PROMPT" >> {marker}\n'
                                    f'case " $* " in *" fetch "*) exec sleep 60;; esac\nexec {real} "$@"')
        started = time.monotonic()
        r = self.run_scan(CONFLICT_SCAN_GIT_TIMEOUT="1")
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(r.returncode, 3)
        self.assertIn("fetch of main failed or timed out after 1s", r.stderr)
        self.assertEqual(set(marker.read_text(encoding="utf-8").split()), {"0"})

    def test_a_second_scan_on_the_same_scratch_skips_by_name(self):
        import fcntl
        lock = self.root / "scratch" / "repo.lock"
        lock.parent.mkdir(parents=True)
        with open(lock, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            r = self.run_scan()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("another scan holds", r.stdout)
        self.assertNotIn("CONFLICT", r.stdout)
        self.assertFalse((self.root / "scratch" / "repo" / ".git").exists())

    def test_a_scratch_whose_reference_checkout_was_removed_is_recloned_by_name(self):
        ref = self.root / "ref"
        self.git(self.root, "clone", "-q", str(self.origin), str(ref))
        r = self.run_scan(CONFLICT_SCAN_REFERENCE=str(ref))
        self.assertEqual(r.returncode, 0, r.stderr)
        alt = self.root / "scratch" / "repo" / ".git" / "objects" / "info" / "alternates"
        self.assertTrue(alt.exists())
        shutil.rmtree(ref)
        again = self.run_scan(CONFLICT_SCAN_REFERENCE=str(ref))
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("an alternate of", again.stderr)
        self.assertIn("re-cloning the scratch", again.stderr)
        self.assertIn("CONFLICT #5", again.stdout)
        self.assertFalse(alt.exists())

    def test_a_dir_without_the_marker_is_never_removed(self):
        ref = self.root / "ref"
        self.git(self.root, "clone", "-q", str(self.origin), str(ref))
        self.assertEqual(self.run_scan(CONFLICT_SCAN_REFERENCE=str(ref)).returncode, 0)
        scratch = self.root / "scratch" / "repo"
        self.assertTrue((scratch / ".conflict-scan-scratch").exists())      # written at clone time
        (scratch / ".conflict-scan-scratch").unlink()                       # now it looks like someone's checkout
        (scratch / "precious.txt").write_text("keep\n", encoding="utf-8")
        shutil.rmtree(ref)
        r = self.run_scan(CONFLICT_SCAN_REFERENCE=str(ref))
        self.assertEqual(r.returncode, 3)
        self.assertIn("no .conflict-scan-scratch", r.stderr)
        self.assertIn("refusing to remove", r.stderr)
        self.assertEqual((scratch / "precious.txt").read_text(encoding="utf-8"), "keep\n")

    def test_a_hung_gh_call_ends_in_a_named_failure(self):
        self.stub(self.bin / "gh", "exec sleep 60")
        r = self.run_scan(CONFLICT_SCAN_GH_TIMEOUT="1")
        self.assertEqual(r.returncode, 3)
        self.assertIn("gh pr list failed, reached its limit or timed out after 1s", r.stderr)


if __name__ == "__main__":
    unittest.main()
