"""#174: ledger prs' sync verification runs in its own scratch repo, never takes stack-land's state lock, bounds every
git call with a timeout, and never blocks behind another verifier. Fakes only: run_git stands in for git."""
import fcntl, importlib.machinery, importlib.util, subprocess, tempfile, unittest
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
STACK_SCRATCH = Path("stack-land-own-scratch")


class Verifier(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.sl = NS(STATE=root, MAIN_CHECKOUT=root / "main", SCRATCH=STACK_SCRATCH, pure_sync_merge=lambda s, p: True)
        self.git_calls, self.git_exc = [], None
        for p in (mock.patch.object(PS, "stack_land", return_value=self.sl),
                  mock.patch.object(PS, "run_git", self.git)):
            p.start()
            self.addCleanup(p.stop)

    def git(self, args, timeout):
        self.git_calls.append((args, timeout))
        if self.git_exc:
            raise self.git_exc
        return "https://example.invalid/repo.git" if "get-url" in args else ""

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

    def test_every_git_call_carries_the_timeout(self):
        PS.SyncVerifier({}).prepare({7, 8})
        self.assertGreaterEqual(len(self.git_calls), 3)          # remote get-url, clone, two fetches
        self.assertTrue(all(t == PS.SYNC_VERIFY_FETCH_TIMEOUT for _, t in self.git_calls))

    def test_the_timeout_comes_from_the_environment(self):
        src = (SCRIPTS / "pr_state.py").read_text(encoding="utf-8")
        self.assertIn('float(os.environ.get("LEDGER_SYNC_VERIFY_FETCH_TIMEOUT", "120"))', src)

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
