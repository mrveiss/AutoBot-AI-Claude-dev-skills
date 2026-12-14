"""ledger beat (#198, #84): a beat renews the key TTL of the caller's own claims, by each claim's own ttl, and
touches no other session's claim. Fake redis with a controllable clock; no network."""
import argparse, importlib.machinery, importlib.util, unittest
from pathlib import Path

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
    def ttl(self, k): return self.exp[k] - self.t if self._live(k) else -2
    def scan_iter(self, pat): return [k for k in list(self.h) if self._live(k) and k.startswith(pat.rstrip("*"))]
    def set(self, k, v, ex=None): self.kv[k] = v
    def xadd(self, *a, **kw): pass


class BeatTtl(unittest.TestCase):
    def setUp(self):
        self.r = FakeR()
        self._as, self._me = LG.AS, LG.me
        LG.me = lambda r: self.who
        self.addCleanup(setattr, LG, "me", self._me)
        self.addCleanup(setattr, LG, "AS", self._as)
        LG.ev = lambda *a, **k: None
        self.who = "owner-a"

    def claim(self, who, id_, ttl):
        self.who = who
        LG.cmd_claim(self.r, argparse.Namespace(kind="pr", id=id_, note="", ttl=ttl, steal=None))

    def beat(self, who):
        self.who = who
        LG.cmd_beat(self.r, argparse.Namespace(quiet=True))

    def test_beat_keeps_claim_alive_past_original_ttl(self):
        self.claim("owner-a", "1", "4h")
        self.r.t = 3 * 3600
        self.beat("owner-a")
        self.r.t = 5 * 3600                       # past the original 4h
        self.assertEqual(self.r.hget("lg:claim:pr:1", "owner"), "owner-a")
        self.assertEqual(self.r.ttl("lg:claim:pr:1"), 2 * 3600)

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


if __name__ == "__main__":
    unittest.main()
