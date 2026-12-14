"""#174: ledger prs' sync verification runs in its own scratch repo, never takes stack-land's state lock, bounds every
git call with a timeout, and never blocks behind another verifier. Fakes only: run_git stands in for git."""
import fcntl, importlib.machinery, importlib.util, os, subprocess, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


PS = load("pr_state_verify", "pr_state.py")
SL = load("sl_verify_git", "stack-land")
STACK_SCRATCH = Path("stack-land-own-scratch")


class VerifierBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.sl = NS(STATE=root, MAIN_CHECKOUT=root / "main", SCRATCH=STACK_SCRATCH, GIT_DEADLINE=None,
                    pure_sync_merge=lambda s, p: True)
        self.git_calls, self.git_exc = [], None
        for p in (mock.patch.object(PS, "stack_land", return_value=self.sl),
                  mock.patch.object(PS, "run_git", self.git)):
            p.start()
            self.addCleanup(p.stop)

    def git(self, args, timeout):
        self.git_calls.append((args, timeout))
        if self.git_exc:
            raise self.git_exc
        if "clone" in args:                                      # git creates the target, with a .git inside
            (Path(args[-1]) / ".git").mkdir(parents=True, exist_ok=True)
        return "https://example.invalid/repo.git" if "get-url" in args else ""


class Verifier(VerifierBase):
    def test_verification_succeeds_while_a_fake_build_holds_the_stack_lock(self):
        build = open(Path(self.tmp.name) / ".lock", "w")
        self.addCleanup(build.close)
        fcntl.flock(build, fcntl.LOCK_EX | fcntl.LOCK_NB)
        v = PS.SyncVerifier({})
        v.prepare({7})
        self.assertTrue(v.ready)
        self.assertEqual(v.why, "")
        self.assertTrue(v.ok("s" * 40, ["p1", "p2"]))
        v.release()
        with self.assertRaises(BlockingIOError):                 # the build's lock was never taken or released
            other = open(Path(self.tmp.name) / ".lock", "w")
            self.addCleanup(other.close)
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_the_scratch_repo_is_private_and_stack_lands_is_restored(self):
        v = PS.SyncVerifier({})
        v.prepare({7})
        self.assertEqual(self.sl.SCRATCH, Path(self.tmp.name) / PS.VERIFY_DIR / "repo")
        self.assertTrue((Path(self.tmp.name) / PS.VERIFY_DIR / ".lock").exists())
        v.release()
        self.assertEqual(self.sl.SCRATCH, STACK_SCRATCH)

    def test_every_git_call_carries_the_timeout_in_prepare_and_in_ok(self):
        first = PS.SyncVerifier({})
        first.prepare({7, 8})
        first.release()
        self.assertGreaterEqual(len(self.git_calls), 3)          # remote get-url, clone, two fetches
        self.assertTrue(all(t == PS.SYNC_VERIFY_FETCH_TIMEOUT for _, t in self.git_calls))
        seen = []
        self.sl.pure_sync_merge = lambda s, p: seen.append(self.sl.GIT_DEADLINE) or True
        v = PS.SyncVerifier({})
        v.prepare({7})
        self.addCleanup(v.release)
        before = time.monotonic()
        self.assertTrue(v.ok("s" * 40, ["p1", "p2"]))
        self.assertEqual(len(seen), 1)                           # a deadline was set for the whole check ...
        self.assertTrue(before < seen[0] <= time.monotonic() + PS.SYNC_VERIFY_FETCH_TIMEOUT)
        self.assertIsNone(self.sl.GIT_DEADLINE)                  # ... and cleared afterwards

    def test_the_timeout_comes_from_the_environment(self):
        with mock.patch.dict(os.environ, {"LEDGER_SYNC_VERIFY_FETCH_TIMEOUT": "7"}):
            mod = load("pr_state_env", "pr_state.py")
        self.assertEqual(mod.SYNC_VERIFY_FETCH_TIMEOUT, 7.0)
        with mock.patch.object(mod, "stack_land", return_value=self.sl), mock.patch.object(mod, "run_git", self.git):
            v = mod.SyncVerifier({})
            v.prepare({7})
            v.release()
        self.assertTrue(all(t == 7.0 for _, t in self.git_calls))

    def test_a_timeout_during_ok_fails_that_pr_and_every_later_one_fast(self):
        calls = []

        def hang(sha, parents):
            calls.append(sha)
            raise subprocess.TimeoutExpired(["git", "checkout"], 1)
        self.sl.pure_sync_merge = hang
        v = PS.SyncVerifier({})
        v.prepare({7})
        repo = Path(self.tmp.name) / PS.VERIFY_DIR / "repo"
        self.assertTrue(repo.exists())                            # the verifier's repo, possibly mid-merge
        self.assertFalse(v.ok("a" * 40, ["p1", "p2"]))
        self.assertFalse(v.ready)
        self.assertTrue(v.why.startswith("sync unverified: a git check timed out after"))
        self.assertFalse(repo.exists())                            # dropped, so the next run reclones clean
        self.assertFalse(v.ok("b" * 40, ["p1", "p2"]))
        self.assertEqual(calls, ["a" * 40])                        # the second PR never reached git
        self.assertIsNone(self.sl.GIT_DEADLINE)

    def test_a_clone_that_times_out_leaves_no_repo_behind_and_the_next_run_clones_again(self):
        repo = Path(self.tmp.name) / PS.VERIFY_DIR / "repo"

        def clone_then_hang(args, timeout):
            if "clone" in args:
                Path(args[-1]).mkdir(parents=True)                # git created the target, then hung
                raise subprocess.TimeoutExpired(["git", "clone"], timeout)
            return self.git(args, timeout)
        with mock.patch.object(PS, "run_git", clone_then_hang):
            v = PS.SyncVerifier({})
            v.prepare({7})
            v.release()
        self.assertFalse(v.ready)
        self.assertFalse((repo / ".git").exists())
        self.assertFalse(repo.with_name("repo.tmp").exists())
        self.git_calls.clear()
        again = PS.SyncVerifier({})
        again.prepare({7})
        self.assertTrue(again.ready)
        self.assertTrue(any("clone" in a for a, _ in self.git_calls))

    def test_a_fetch_timeout_is_a_named_warning_and_the_pr_is_unverified_not_hung(self):
        self.git_exc = subprocess.TimeoutExpired(["git", "fetch"], 5)
        v = PS.SyncVerifier({})
        v.prepare({7})
        self.assertFalse(v.ready)
        self.assertEqual(v.why, "sync unverified: a git clone/fetch timed out after 5s")
        self.assertFalse(v.ok("s" * 40, ["p1", "p2"]))
        v.release()
        self.assertEqual(self.sl.SCRATCH, STACK_SCRATCH)

    def test_a_git_failure_is_named_and_fails_closed(self):
        self.git_exc = RuntimeError("fatal: could not read")
        v = PS.SyncVerifier({})
        v.prepare({7})
        self.assertEqual(v.why, "scratch unavailable: fatal: could not read")
        self.assertFalse(v.ok("s" * 40, []))

    def test_two_verifiers_at_once_give_one_result_and_one_named_skip(self):
        first, second = PS.SyncVerifier({}), PS.SyncVerifier({})
        first.prepare({7})
        second.prepare({7})
        self.assertTrue(first.ready)
        self.assertFalse(second.ready)
        self.assertEqual(second.why, "another ledger prs is verifying (verifier scratch lock held)")
        self.assertFalse(second.ok("s" * 40, ["p1", "p2"]))
        self.assertEqual(self.sl.SCRATCH, Path(self.tmp.name) / PS.VERIFY_DIR / "repo")   # the skip did not touch it
        first.release()
        third = PS.SyncVerifier({})
        third.prepare({7})
        self.assertTrue(third.ready)
        third.release()


class ScratchGit(unittest.TestCase):
    """stack-land's git(): unbounded by default (existing callers unchanged), bounded by `timeout` or GIT_DEADLINE, and
    always through the one runner pr-coordinator.sh_rc (#185): no second subprocess path."""
    def setUp(self):
        self.addCleanup(setattr, SL, "GIT_DEADLINE", None)
        pc = mock.Mock()
        pc.sh_rc.return_value = (0, "out", "")
        for p in (mock.patch.object(SL, "pc", return_value=pc), mock.patch.object(SL.subprocess, "run")):
            p.start()
            self.addCleanup(p.stop)
        self.pc, self.run = pc, SL.subprocess.run

    def test_default_call_carries_no_timeout(self):
        self.assertEqual(SL.git("status"), (0, "out", ""))
        self.assertNotIn("timeout", self.pc.sh_rc.call_args.kwargs)
        self.run.assert_not_called()

    def test_an_explicit_timeout_bounds_the_call_through_the_runner(self):
        self.assertEqual(SL.git("status", timeout=5), (0, "out", ""))
        self.assertEqual(self.pc.sh_rc.call_args.kwargs["timeout"], 5)
        self.run.assert_not_called()

    def test_the_deadline_bounds_every_call_made_under_it(self):
        SL.GIT_DEADLINE = time.monotonic() + 50
        SL.git("merge-base", "x")
        self.assertTrue(0 < self.pc.sh_rc.call_args.kwargs["timeout"] <= 50)

    def test_a_spent_deadline_raises_timeout_without_running_git(self):
        SL.GIT_DEADLINE = time.monotonic() - 1
        with self.assertRaises(subprocess.TimeoutExpired):
            SL.git("checkout", "x")
        self.pc.sh_rc.assert_not_called()


class Budget(VerifierBase):
    """#185: one run-level budget is shared by _sync and every ok(); PRs past it are reported, not verified."""
    def test_a_spent_budget_leaves_the_pr_unverified_and_says_so(self):
        v = PS.SyncVerifier({})
        v.prepare({7})
        self.addCleanup(v.release)
        self.assertTrue(v.ready)
        v.deadline = time.monotonic() - 1
        self.assertFalse(v.ok("s" * 40, ["p1", "p2"]))
        self.assertEqual(v.why, PS.BUDGET_SPENT)

    def test_a_spent_budget_stops_the_sync_before_any_git_call(self):
        with mock.patch.object(PS, "SYNC_VERIFY_BUDGET", -1):
            v = PS.SyncVerifier({})
            v.prepare({7})
            v.release()
        self.assertFalse(v.ready)
        self.assertEqual(v.why, "budget spent")
        self.assertEqual(self.git_calls, [])

    def test_one_deadline_is_shared_and_caps_each_call(self):
        seen = []
        self.sl.pure_sync_merge = lambda s, p: seen.append(self.sl.GIT_DEADLINE) or True
        with mock.patch.object(PS, "SYNC_VERIFY_BUDGET", 30):
            v = PS.SyncVerifier({})
            v.prepare({7})
            self.addCleanup(v.release)
            self.assertTrue(v.ok("a" * 40, ["p1", "p2"]))
            self.assertTrue(v.ok("b" * 40, ["p1", "p2"]))
        self.assertTrue(all(t <= 30 for _, t in self.git_calls))
        self.assertTrue(all(d <= v.deadline + 0.001 for d in seen))

    def test_the_budget_comes_from_the_environment(self):
        with mock.patch.dict(os.environ, {"LEDGER_SYNC_VERIFY_BUDGET": "9"}):
            self.assertEqual(load("pr_state_budget_env", "pr_state.py").SYNC_VERIFY_BUDGET, 9.0)

    def test_the_report_names_a_spent_budget(self):
        with mock.patch.object(PS, "SYNC_VERIFY_BUDGET", -1):
            v = PS.SyncVerifier({})
            v.prepare({7})
            v.release()
        self.assertEqual(f"sync not verified: {v.why}", "sync not verified: budget spent")
