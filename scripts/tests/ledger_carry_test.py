"""ledger: carried approve (`record_carry`, `current`, `cmd_review` clearing it) and the `stale` CI label (#96). No redis, no gh."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "ledger")
loader = importlib.machinery.SourceFileLoader("ledger_under_test", PATH)
LG = importlib.util.module_from_spec(importlib.util.spec_from_loader("ledger_under_test", loader))
loader.exec_module(LG)
A, B, M = "a" * 40, "b" * 40, "c" * 40


class FakeR:
    def __init__(self, **h): self.h, self.events = {"lg:pr:7": dict(h)}, []
    def hgetall(self, k): return dict(self.h.get(k, {}))
    def hget(self, k, f): return self.h.get(k, {}).get(f)
    def hset(self, k, mapping): self.h.setdefault(k, {}).update(mapping)
    def hdel(self, k, *fields): [self.h.get(k, {}).pop(f, None) for f in fields]
    def xadd(self, stream, body, **kw): self.events.append(body)


class Base(unittest.TestCase):
    def setUp(self):
        self._as = LG.AS
        LG.AS = "pr-coordinator"
        self.addCleanup(setattr, LG, "AS", self._as)


class Carry(Base):
    def test_carry_recorded_names_both_parents_and_makes_head_current(self):
        r = FakeR(review_verdict="approve", review_sha=A, head=B)
        self.assertEqual(LG.record_carry(r, "7", A, B, M), "")
        d = r.hgetall("lg:pr:7")
        self.assertEqual((d["carried_sha"], d["carried_from"], d["carried_main_parent"]), (B, A, M))
        self.assertTrue(LG.current(d))
        self.assertEqual(r.events[-1]["type"], "review.carried")
        self.assertEqual((r.events[-1]["approved"], r.events[-1]["main_parent"]), (A[:9], M[:9]))

    def test_unapproved_or_wrong_base_is_refused(self):
        self.assertIn("no approve", LG.record_carry(FakeR(review_verdict="blocked", review_sha=A), "7", A, B, M))
        self.assertIn("no approve", LG.record_carry(FakeR(review_verdict="approve", review_sha=A), "7", "d" * 40, B, M))

    def test_carry_chains_from_a_carried_head(self):
        r = FakeR(review_verdict="approve", review_sha=A, head=B)
        LG.record_carry(r, "7", A, B, M)
        self.assertEqual(LG.record_carry(r, "7", B, "e" * 40, M), "")

    def test_without_carry_a_moved_head_is_stale(self):
        self.assertFalse(LG.current({"head": B, "review_sha": A, "review_verdict": "approve"}))

    def test_new_review_clears_the_carry(self):
        r = FakeR(review_verdict="approve", review_sha=A, head=B)
        LG.record_carry(r, "7", A, B, M)
        LG.gh = lambda *a, **k: type("P", (), {"returncode": 0, "stdout": B})()
        LG.cmd_review(r, type("A", (), {"pr": "7", "sha": B, "verdict": "blocked", "note": ""})())
        self.assertNotIn("carried_sha", r.hgetall("lg:pr:7"))


class StaleCi(Base):
    def d(self, **kw):
        return {"state": "OPEN", "head": B, "ci": "red", "ci_sha": A, "ci_ts": "100", "review_verdict": "approve",
                "review_sha": B, "review_ts": "200", **kw}

    def test_result_for_an_older_head_than_the_approved_one_is_stale(self):
        self.assertEqual(LG.ci_label(self.d()), "stale")
        self.assertEqual(LG.ci_label(self.d(ci="incomplete")), "stale")
        self.assertIn(" stale ", LG.row(FakeR(), 7, self.d()))
        self.assertNotIn("fails:", LG.row(FakeR(), 7, self.d(fails="smoke-test")))

    def test_result_at_the_approved_head_keeps_its_state(self):
        self.assertEqual(LG.ci_label(self.d(ci_sha=B)), "red")

    def test_ci_newer_than_the_approve_is_not_stale(self):
        self.assertEqual(LG.ci_label(self.d(ci_ts="300")), "red")

    def test_ci_older_than_the_carried_head_is_stale(self):
        d = self.d(review_sha=A, carried_sha=B, carried_ts="200")
        self.assertEqual(LG.ci_label(d), "stale")
        self.assertEqual(LG.ci_label({**d, "ci_sha": B}), "red")

    def test_no_approve_no_stale(self):
        self.assertEqual(LG.ci_label(self.d(review_verdict="blocked")), "red")


if __name__ == "__main__":
    unittest.main()
