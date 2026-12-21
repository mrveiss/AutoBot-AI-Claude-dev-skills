"""ledger beat (#198, #84): a beat renews the key TTL of the caller's own claims, by each claim's own ttl, and
touches no other session's claim. Fake redis with a controllable clock; no network."""
import argparse, contextlib, importlib.machinery, importlib.util, io, sys, types, unittest
from pathlib import Path

try:
    import redis.exceptions  # noqa: F401
except ImportError:  # the ledger imports WatchError lazily; stand in for it where redis-py is absent
    _exc = types.ModuleType("redis.exceptions"); _exc.WatchError = type("WatchError", (Exception,), {})
    sys.modules.update({"redis": types.ModuleType("redis"), "redis.exceptions": _exc})

PATH = str(Path(__file__).resolve().parents[1] / "ledger")
loader = importlib.machinery.SourceFileLoader("ledger_beat_under_test", PATH)
LG = importlib.util.module_from_spec(importlib.util.spec_from_loader("ledger_beat_under_test", loader))
loader.exec_module(LG)


class FakeR:
    """Hashes + per-key absolute expiry against a manual clock `t`."""
    def __init__(self): self.h, self.exp, self.t, self.kv = {}, {}, 0, {}
    def _live(self, k):
        if k in self.exp and self.exp[k] <= self.t:
            self.h.pop(k, None); self.exp.pop(k)
        return k in self.h
    def hgetall(self, k): return dict(self.h[k]) if self._live(k) else {}
    def hget(self, k, f): return self.h[k].get(f) if self._live(k) else None
    def hset(self, k, f=None, v=None, mapping=None):
        self._live(k); d = self.h.setdefault(k, {})
        d.update(mapping or {f: v}); d = {a: str(b) for a, b in d.items()}; self.h[k] = d
    def expire(self, k, s): self.exp[k] = self.t + s
    def ttl(self, k): return (self.exp[k] - self.t if k in self.exp else -1) if self._live(k) else -2
    def scan_iter(self, pat): return [k for k in list(self.h) if self._live(k) and k.startswith(pat.rstrip("*"))]
    def set(self, k, v, ex=None): self.kv[k] = v
    def delete(self, k): self.h.pop(k, None); self.exp.pop(k, None); return 1
    def get(self, k): return self.kv.get(k)
    def xadd(self, *a, **kw): pass
    def pipeline(self): return FakePipe(self)


class FakePipe:
    """redis-py pipeline: commands run at once after watch() until multi(), else buffer until execute().
    `r.on_watch` (if set) runs once at watch() time, to inject a concurrent change before the transaction reads."""
    def __init__(self, r): self.r, self.buf, self.immediate, self.watched = r, [], False, False
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def watch(self, *keys):
        self.watched, self.r.watches = True, getattr(self.r, "watches", 0) + 1
        self.immediate, hook, self.r.on_watch = True, getattr(self.r, "on_watch", None), None
        if hook: hook()
    def unwatch(self): self.immediate = False
    def multi(self): self.immediate = False
    def _do(self, name, *a, **kw):
        if self.immediate: return getattr(self.r, name)(*a, **kw)
        self.buf.append((name, a, kw)); return self
    def hget(self, *a): return self._do("hget", *a)
    def hmget(self, k, *fields):
        if self.immediate: return [self.r.hget(k, f) for f in fields]
        self.buf.append(("hmget", (k, *fields), {})); return self
    def ttl(self, *a): return self._do("ttl", *a)
    def hset(self, *a, **kw): return self._do("hset", *a, **kw)
    def expire(self, *a): return self._do("expire", *a)
    def execute(self):
        if self.watched and getattr(self.r, "conflicts", 0) > 0:
            self.r.conflicts -= 1; self.buf = []; raise sys.modules["redis.exceptions"].WatchError()
        out = [self.hmget_now(*a) if n == "hmget" else getattr(self.r, n)(*a, **kw) for n, a, kw in self.buf]
        self.buf = []; return out
    def hmget_now(self, k, *fields): return [self.r.hget(k, f) for f in fields]


class BeatTtl(unittest.TestCase):
    def setUp(self):
        self.r = FakeR()
        self._as, self._me = LG.AS, LG.me
        LG.me = lambda r: self.who
        self.addCleanup(setattr, LG, "me", self._me)
        self.addCleanup(setattr, LG, "AS", self._as)
        self._ev = LG.ev
        LG.ev = lambda *a, **k: None
        self.addCleanup(setattr, LG, "ev", self._ev)
        self.who = "owner-a"
        self.r.on_watch = None
        self._sleep = LG.time.sleep
        LG.time.sleep = lambda s: None
        self.addCleanup(setattr, LG.time, "sleep", self._sleep)

    def claim(self, who, id_, ttl):
        self.who = who
        LG.cmd_claim(self.r, argparse.Namespace(kind="pr", id=id_, note="", ttl=ttl, steal=None))

    def beat(self, who, quiet=True):
        self.who = who
        LG.cmd_beat(self.r, argparse.Namespace(quiet=quiet))

    def test_beat_keeps_claim_alive_past_original_ttl(self):
        self.claim("owner-a", "1", "4h")
        self.r.t = 3 * 3600
        self.beat("owner-a")
        self.r.t = 5 * 3600                       # past the original 4h
        self.assertEqual(self.r.hget("lg:claim:pr:1", "owner"), "owner-a")
        self.assertEqual(self.r.ttl("lg:claim:pr:1"), 2 * 3600)

    def test_beat_renews_the_lapse_record_so_a_long_claim_still_names_its_owner(self):
        self.claim("owner-a", "1", "1d")
        for hour in range(20, 141, 20):           # 7 beats: the claim lives 140h, past the 7-day memory's first 6 days
            self.r.t = hour * 3600
            self.beat("owner-a")
        self.assertEqual(self.r.hget("lg:claim:pr:1", "owner"), "owner-a")
        self.assertEqual(self.r.ttl("lg:last:pr:1"), LG.LAPSE_MEMORY_S)   # un-renewed it would have 28h left
        self.assertEqual(self.r.hget("lg:last:pr:1", "owner"), "owner-a")

    def test_without_beat_claim_expires(self):
        self.claim("owner-a", "1", "4h")
        self.r.t = 5 * 3600
        self.assertEqual(self.r.hgetall("lg:claim:pr:1"), {})

    def test_beat_uses_each_claims_own_ttl(self):
        self.claim("owner-a", "1", "30m"); self.claim("owner-a", "2", "2d")
        self.r.t = 600
        self.beat("owner-a")
        self.assertEqual((self.r.ttl("lg:claim:pr:1"), self.r.ttl("lg:claim:pr:2")), (1800, 2 * 86400))

    def test_other_sessions_claim_ttl_untouched(self):
        self.claim("owner-a", "1", "4h"); self.claim("owner-b", "2", "4h")
        self.r.t = 3 * 3600
        self.beat("owner-a")
        self.assertEqual(self.r.ttl("lg:claim:pr:2"), 3600)      # b's key kept its original countdown
        self.assertEqual(self.r.ttl("lg:claim:pr:1"), 4 * 3600)

    def test_legacy_claim_without_stored_ttl_gets_default(self):
        self.r.hset("lg:claim:pr:9", mapping={"owner": "owner-a", "heartbeat": "0"}); self.r.expire("lg:claim:pr:9", 60)
        self.beat("owner-a")
        self.assertEqual(self.r.ttl("lg:claim:pr:9"), LG.CLAIM_TTL_DEFAULT)

    def test_legacy_claim_with_longer_remaining_ttl_is_never_shortened(self):
        self.r.hset("lg:claim:pr:9", mapping={"owner": "owner-a", "heartbeat": "0"})
        self.r.expire("lg:claim:pr:9", 2 * 86400)
        self.beat("owner-a")                                       # legacy `--ttl 2d` claim: no stored ttl
        self.assertEqual(self.r.ttl("lg:claim:pr:9"), 2 * 86400)
        self.r.t = 86400
        self.beat("owner-a")
        self.assertEqual(self.r.ttl("lg:claim:pr:9"), 86400)       # kept its remaining 1d, not cut to 4h

    def test_beat_never_renews_a_claim_stolen_before_the_write(self):
        self.claim("owner-a", "1", "4h")
        self.r.t = 3600
        def steal():
            self.r.hset("lg:claim:pr:1", mapping={"owner": "owner-b", "heartbeat": "5", "ttl": 600})
            self.r.expire("lg:claim:pr:1", 600)
        self.r.on_watch = steal
        self.beat("owner-a")
        d = self.r.hgetall("lg:claim:pr:1")
        self.assertEqual((d["owner"], d["heartbeat"], self.r.ttl("lg:claim:pr:1")), ("owner-b", "5", 600))

    def test_beat_never_recreates_a_claim_that_expired_before_the_write(self):
        self.claim("owner-a", "1", "4h")
        def lapse(): self.r.t = 5 * 3600
        self.r.on_watch = lapse
        self.beat("owner-a")
        self.assertNotIn("lg:claim:pr:1", self.r.h)

    def test_takeover_moves_claims_and_beat_follows_the_new_name(self):
        self.claim("old-name", "1", "30m")
        self.r.t = 600
        self.who = "new-name"
        self.assertEqual(LG._takeover(self.r, "old-name", "new-name"), 1)
        self.beat("old-name")                                      # retired name owns nothing
        self.assertEqual(self.r.ttl("lg:claim:pr:1"), 1800 - 600)
        self.beat("new-name")
        self.assertEqual(self.r.ttl("lg:claim:pr:1"), 1800)

    def test_legacy_claim_without_expiry_stays_without_expiry(self):
        self.r.hset("lg:claim:pr:9", mapping={"owner": "owner-a", "heartbeat": "0"})
        self.beat("owner-a")
        self.assertNotIn("lg:claim:pr:9", self.r.exp)
        self.assertNotEqual(self.r.hget("lg:claim:pr:9", "heartbeat"), "0")

    def test_one_watch_conflict_is_retried_then_succeeds(self):
        self.claim("owner-a", "1", "4h")
        self.r.t = 3600
        self.r.conflicts, self.r.watches = 1, 0
        self.beat("owner-a")
        self.assertEqual((self.r.watches, self.r.ttl("lg:claim:pr:1")), (2, 4 * 3600))

    def test_persistent_conflict_is_capped_and_warns_naming_the_key(self):
        self.claim("owner-a", "1", "4h")
        self.r.t = 3600
        self.r.conflicts, self.r.watches = 99, 0
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.beat("owner-a")
        self.assertEqual(self.r.watches, LG.BEAT_RETRIES)
        self.assertIn("lg:claim:pr:1", err.getvalue())
        self.assertEqual(self.r.ttl("lg:claim:pr:1"), 3 * 3600)    # skipped, untouched

    def test_summary_counts_renewed_and_skipped_apart(self):
        self.claim("owner-a", "1", "4h"); self.claim("owner-b", "2", "4h")
        self.r.conflicts = 99
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.beat("owner-a", quiet=False)
        self.assertIn("0 claim(s) refreshed, 1 skipped", out.getvalue())   # b's claim is neither renewed nor skipped
        self.r.conflicts = 0
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.beat("owner-a", quiet=False)
        self.assertIn("1 claim(s) refreshed", out.getvalue())
        self.assertNotIn("skipped", out.getvalue())

    def test_warn_still_shows_under_quiet(self):
        self.claim("owner-a", "1", "4h")
        self.r.conflicts = 99
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.beat("owner-a", quiet=True)
        self.assertIn("WARN", err.getvalue())


if __name__ == "__main__":
    unittest.main()
