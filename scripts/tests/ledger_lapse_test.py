"""ledger claim (#84): a worktree claim that lapsed while its owner is alive and the directory exists is refused to
another session; a lapse records one `expire` event; an owner that is gone loses it. Fake redis; no network."""
import argparse, contextlib, importlib.machinery, importlib.util, io, shutil, subprocess, sys, tempfile, time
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
        self.dir_exists = True
        LG._worktree_exists = lambda ident: self.dir_exists
        self.addCleanup(setattr, LG, "AS", None)
        claim(self.r, "owner")
        self.r.h.pop("lg:claim:worktree:wt")   # the TTL lapses

    def test_expired_claim_with_live_owner_and_directory_is_refused(self):
        self.r.kv["lg:alive:owner"] = str(time.time())
        rc, out = claim(self.r, "other")
        self.assertEqual(rc, 1)
        self.assertIn("owner", out)
        self.assertEqual([e["type"] for e in self.r.events].count("expire"), 1)
        claim(self.r, "other")
        self.assertEqual([e["type"] for e in self.r.events].count("expire"), 1)   # one event per lapse

    def test_steal_overrides_the_refusal(self):
        self.r.kv["lg:alive:owner"] = str(time.time())
        self.assertEqual(claim(self.r, "other", steal="agreed")[0], 0)

    def test_expired_claim_with_gone_owner_succeeds_and_records_prev(self):
        rc, _ = claim(self.r, "other")   # no beat for "owner"
        self.assertEqual(rc, 0)
        self.assertEqual(self.r.hget("lg:claim:worktree:wt", "owner"), "other")
        self.assertEqual(self.r.events[-1]["type"], "claim")
        self.assertEqual([e for e in self.r.events if e["type"] == "expire"][0]["owner"], "owner")

    def test_missing_directory_does_not_block(self):
        self.r.kv["lg:alive:owner"] = str(time.time())
        self.dir_exists = False
        self.assertEqual(claim(self.r, "other")[0], 0)

    def test_released_claim_is_a_deliberate_handover(self):
        self.r.kv["lg:alive:owner"] = str(time.time())
        claim(self.r, "owner")
        LG.AS = "owner"
        LG.cmd_release(self.r, argparse.Namespace(kind="worktree", id="wt"))
        self.assertEqual(claim(self.r, "other")[0], 0)

    def test_who_names_the_lapse(self):
        self.r.kv["lg:alive:owner"] = str(time.time())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            LG.cmd_who(self.r, argparse.Namespace(kind="worktree", id="wt"))
        self.assertIn("lapsed", out.getvalue())
        self.assertIn("alive", out.getvalue())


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


if __name__ == "__main__":
    unittest.main()
