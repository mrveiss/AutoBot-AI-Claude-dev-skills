"""ledger claim (#84): a lapsed or released worktree claim is takeable (owner decision 2026-12-21), but while the
previous owner is alive and the directory exists only after the worktree is checked: clean, or its branch pushed with
the remote at the local head. The take-over names the previous owner in the ledger; a lapse records one `expire`
event; an owner that is gone loses the claim. Fake redis for the claim paths; real git for the safety check."""
import argparse, os, contextlib, importlib.machinery, importlib.util, io, shutil, subprocess, sys, tempfile, time
import types, unittest
from pathlib import Path
from unittest import mock

try:
    import redis.exceptions  # noqa: F401
except ImportError:
    _exc = types.ModuleType("redis.exceptions"); _exc.WatchError = type("WatchError", (Exception,), {})
    sys.modules.update({"redis": types.ModuleType("redis"), "redis.exceptions": _exc})

PATH = str(Path(__file__).resolve().parents[1] / "ledger")
loader = importlib.machinery.SourceFileLoader("ledger_lapse_under_test", PATH)
LG = importlib.util.module_from_spec(importlib.util.spec_from_loader("ledger_lapse_under_test", loader))
loader.exec_module(LG)


class FakeR:
    def __init__(self): self.h, self.kv, self.events = {}, {}, []
    def hgetall(self, k): return dict(self.h.get(k, {}))
    def hget(self, k, f): return self.h.get(k, {}).get(f)
    def hset(self, k, f=None, v=None, mapping=None):
        self.h.setdefault(k, {}).update({a: str(b) for a, b in (mapping or {f: v}).items()})
    def hsetnx(self, k, f, v):
        if f in self.h.get(k, {}): return 0
        self.hset(k, f, v); return 1
    def exists(self, k): return k in self.h
    def expire(self, k, s): pass
    def delete(self, *ks): [self.h.pop(k, None) for k in ks]
    def get(self, k): return self.kv.get(k)
    def xadd(self, stream, body, **kw): self.events.append(body)


def claim(r, who, ident="wt", steal=None):
    LG.AS = who
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = LG.cmd_claim(r, argparse.Namespace(kind="worktree", id=ident, note="", ttl="4h", steal=steal))
    return rc, out.getvalue()


class Lapse(unittest.TestCase):
    def setUp(self):
        self.r = FakeR()
        self.unsafe = ""                       # _unsafe_to_take also answers "" for a directory that is gone
        patch = mock.patch.object(LG, "_unsafe_to_take", lambda *a: self.unsafe)
        patch.start()
        self.addCleanup(patch.stop)
        self.exists = True
        patch2 = mock.patch.object(LG, "_worktree_exists", lambda *a: self.exists)
        patch2.start()
        self.addCleanup(patch2.stop)
        patch3 = mock.patch.object(LG, "_locate", lambda *a: (None, LG.GONE) if not self.exists else (Path("/x"), ""))
        patch3.start()
        self.addCleanup(patch3.stop)
        self.addCleanup(setattr, LG, "AS", None)
        claim(self.r, "owner")
        self.r.h.pop("lg:claim:worktree:wt")   # the TTL lapses

    def test_expired_claim_with_live_owner_and_an_unsafe_worktree_is_refused(self):
        self.r.kv["lg:alive:owner"] = str(time.time())
        self.unsafe = "it has uncommitted changes and branch x is not pushed at its local head"
        rc, out = claim(self.r, "other")
        self.assertEqual(rc, 1)
        self.assertIn("owner", out)
        self.assertIn("not safe to take: it has uncommitted changes", out)
        self.assertEqual([e["type"] for e in self.r.events].count("expire"), 1)
        claim(self.r, "other")
        self.assertEqual([e["type"] for e in self.r.events].count("expire"), 1)   # one event per lapse

    def test_expired_claim_with_live_owner_and_a_safe_worktree_is_taken_and_names_the_previous_owner(self):
        self.r.kv["lg:alive:owner"] = str(time.time())
        rc, out = claim(self.r, "other")                     # self.unsafe == "": clean, or pushed at the local head
        self.assertEqual(rc, 0)
        self.assertIn("taken over from owner by other", out)
        self.assertEqual(self.r.hget("lg:claim:worktree:wt", "owner"), "other")
        self.assertEqual((self.r.events[-1]["type"], self.r.events[-1]["prev"]), ("claim", "owner"))

    def test_a_missing_directory_with_a_live_owner_is_refused(self):
        self.r.kv["lg:alive:owner"] = str(time.time())
        self.exists = False
        rc, out = claim(self.r, "other")
        self.assertEqual(rc, 1)
        self.assertIn("directory is missing", out)

    def test_a_missing_directory_with_a_dead_owner_is_taken_over(self):
        self.exists = False                                   # no beat for "owner"
        rc, out = claim(self.r, "other")
        self.assertEqual(rc, 0)
        self.assertIn("taken over from owner by other", out)

    def test_a_takeover_keeps_the_lapsed_path_when_the_taker_cannot_resolve_one(self):
        self.r.hset("lg:last:worktree:wt", "path", "/recorded/wt")
        with mock.patch.object(LG, "_claim_path", lambda ident: ""):
            self.assertEqual(claim(self.r, "other")[0], 0)
        self.assertEqual(self.r.hget("lg:claim:worktree:wt", "path"), "/recorded/wt")
        self.assertEqual(self.r.hget("lg:last:worktree:wt", "path"), "/recorded/wt")

    def test_a_dead_owner_dirty_worktree_is_taken_over_unchecked(self):
        self.unsafe = "it has uncommitted changes"      # no beat for "owner": the orphan rule skips the check
        rc, out = claim(self.r, "other")
        self.assertEqual(rc, 0)
        self.assertIn("taken over from owner by other", out)

    def test_steal_overrides_the_refusal(self):
        self.r.kv["lg:alive:owner"] = str(time.time())
        self.unsafe = "dirty"
        self.assertEqual(claim(self.r, "other", steal="agreed")[0], 0)

    def test_expired_claim_with_gone_owner_succeeds_and_records_prev(self):
        rc, _ = claim(self.r, "other")   # no beat for "owner"
        self.assertEqual(rc, 0)
        self.assertEqual(self.r.hget("lg:claim:worktree:wt", "owner"), "other")
        self.assertEqual(self.r.events[-1]["type"], "claim")
        self.assertEqual(self.r.events[-1]["prev"], "owner")
        self.assertEqual([e for e in self.r.events if e["type"] == "expire"][0]["owner"], "owner")

    def release(self):
        self.r.kv["lg:alive:owner"] = str(time.time())
        claim(self.r, "owner")
        LG.AS = "owner"
        LG.cmd_release(self.r, argparse.Namespace(kind="worktree", id="wt"))

    def test_released_claim_is_takeable_when_the_worktree_is_safe_and_names_who_released(self):
        self.release()
        rc, out = claim(self.r, "other")
        self.assertEqual(rc, 0)
        self.assertEqual(self.r.events[-1]["prev"], "owner")
        expired = [e["type"] for e in self.r.events].count("expire")
        self.assertEqual(expired, 1, "only setUp's lapse: a release is not one")

    def test_released_claim_over_an_unsafe_worktree_is_refused_naming_the_releaser(self):
        self.release()
        self.unsafe = "it has uncommitted changes and branch x is not pushed at its local head"
        rc, out = claim(self.r, "other")
        self.assertEqual(rc, 1)
        self.assertIn("owner released", out)
        self.assertIn("not safe to take", out)

    def test_who_names_the_lapse(self):
        self.r.kv["lg:alive:owner"] = str(time.time())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            LG.cmd_who(self.r, argparse.Namespace(kind="worktree", id="wt"))
        self.assertIn("lapsed", out.getvalue())
        self.assertIn("alive", out.getvalue())

    def test_who_names_the_release(self):
        self.release()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            LG.cmd_who(self.r, argparse.Namespace(kind="worktree", id="wt"))
        self.assertIn("released", out.getvalue())


class WorktreeExists(unittest.TestCase):
    """_worktree_exists asks git about a configured repository, matches the path, and fails closed (#84)."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / "repo"
        git = lambda *a, cwd=self.repo: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
        self.repo.mkdir()
        git("init", "-q", "-b", "main")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i")
        git("worktree", "add", "-q", str(self.tmp / "wt-live"), "-b", "live")
        patch = mock.patch.object(LG, "WORKTREE_REPO_ROOT", str(self.repo))
        patch.start()
        self.addCleanup(patch.stop)
        self.real = importlib.machinery.SourceFileLoader("ledger_real_wt", PATH)

    def check(self, ident):
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("ledger_real_wt", self.real))
        self.real.exec_module(mod)
        mod.WORKTREE_REPO_ROOT = LG.WORKTREE_REPO_ROOT
        return mod._worktree_exists(ident)

    def test_name_and_full_path_match_a_directory_that_exists(self):
        self.assertTrue(self.check("wt-live"))
        self.assertTrue(self.check(str(self.tmp / "wt-live")))

    def test_unknown_name_and_a_removed_directory_do_not_match(self):
        self.assertFalse(self.check("other"))
        shutil.rmtree(self.tmp / "wt-live")
        self.assertFalse(self.check("wt-live"))

    def test_git_failure_fails_closed(self):
        LG.WORKTREE_REPO_ROOT = str(self.tmp / "not-a-repo")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertTrue(self.check("anything"))
        self.assertIn("LEDGER_REPO_ROOT", err.getvalue())


class UnsafeToTake(unittest.TestCase):
    """_unsafe_to_take against real git: safe only when clean AND the branch is on origin at the local head; a dirty
    tree is never safe; an unreadable remote or a detached HEAD is a reason, never a pass."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        ident = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        self.git = lambda *a, cwd=None: subprocess.run(["git", *ident, *a], cwd=cwd or self.repo, check=True,
                                                       capture_output=True)
        self.repo, self.origin = self.tmp / "repo", self.tmp / "origin.git"
        self.git("init", "-q", "--bare", str(self.origin), cwd=self.tmp)
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=self.tmp)
        self.git("remote", "add", "origin", str(self.origin))
        self.git("commit", "-q", "--allow-empty", "-m", "i")
        self.git("push", "-q", "origin", "main")
        self.wt = self.tmp / "wt-live"
        self.git("worktree", "add", "-q", str(self.wt), "-b", "feat")
        patch = mock.patch.object(LG, "WORKTREE_REPO_ROOT", str(self.repo))
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_clean_worktree_pushed_at_its_local_head_is_safe(self):
        self.git("push", "-q", "origin", "feat", cwd=self.wt)
        self.assertEqual(LG._unsafe_to_take(self.wt), "")

    def test_a_clean_but_unpushed_worktree_is_not_safe(self):
        self.assertIn("branch feat is not pushed", LG._unsafe_to_take(self.wt))

    def test_a_dirty_worktree_is_never_safe_whatever_its_push_state(self):
        (self.wt / "f.txt").write_text("work", encoding="utf-8")
        self.assertEqual(LG._unsafe_to_take(self.wt), "it has uncommitted changes")        # unpushed
        self.git("push", "-q", "origin", "feat", cwd=self.wt)
        self.assertEqual(LG._unsafe_to_take(self.wt), "it has uncommitted changes")        # pushed at the local head

    def test_a_clean_worktree_pushed_behind_its_local_head_is_not_safe(self):
        self.git("push", "-q", "origin", "feat", cwd=self.wt)
        self.git("commit", "-q", "--allow-empty", "-m", "local only", cwd=self.wt)
        self.assertIn("not pushed at its local head", LG._unsafe_to_take(self.wt))

    def test_a_clean_worktree_with_an_unreadable_remote_is_not_safe(self):
        self.git("remote", "set-url", "origin", str(self.tmp / "gone.git"))
        self.assertIn("remote could not be read", LG._unsafe_to_take(self.wt))

class Locate(unittest.TestCase):
    """_locate/_lapsed_takeover against real git: "missing" is decided on disk from the recorded path; a cwd that
    cannot list the worktree never reads as missing (#84)."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.other = self.tmp / "other-repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.other)], check=True, capture_output=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.other)                                       # a cwd in another repo
        patch = mock.patch.object(LG, "WORKTREE_REPO_ROOT", "")
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_recorded_path_present_on_disk_is_not_missing_whatever_git_lists(self):
        d = self.tmp / "wt-live"
        d.mkdir()
        self.assertEqual(LG._locate("wt-live", str(d)), (d, ""))
        self.assertTrue(LG._worktree_exists("wt-live", str(d)))

    def test_a_recorded_path_gone_from_disk_is_missing(self):
        self.assertFalse(LG._worktree_exists("wt-live", str(self.tmp / "nope")))

    def test_wrong_cwd_without_a_recorded_path_is_unknown_never_missing(self):
        loc, why = LG._locate("wt-live")
        self.assertIsNone(loc)
        self.assertNotEqual(why, LG.GONE)
        self.assertIn("LEDGER_REPO_ROOT", why)
        self.assertTrue(LG._worktree_exists("wt-live"))

    def test_the_recorded_path_is_canonical(self):
        d = self.tmp / "a"
        d.mkdir()
        want = os.path.realpath(d / "wt-new")                      # the directory does not exist yet
        self.assertEqual(LG._claim_path(f"{d}/sub/../wt-new/"), want)

    def test_claim_records_the_absolute_path(self):
        self.assertEqual(LG._claim_path(str(self.tmp / "x")), str(self.tmp / "x"))
        self.assertEqual(LG._claim_path("not-listed"), "")


if __name__ == "__main__":
    unittest.main()
