"""ledger poll: reviewThreads + mergeable ride the one GraphQL QUERY; update_pr stores threads / threads_coderabbit /
mergeable; row() shows them; (`prs --attention` is now live, tested in ledger_prs_test). No redis, no gh."""
import contextlib, importlib.machinery, importlib.util, io, types, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "ledger")
loader = importlib.machinery.SourceFileLoader("ledger_threads_under_test", PATH)
LG = importlib.util.module_from_spec(importlib.util.spec_from_loader("ledger_threads_under_test", loader))
loader.exec_module(LG)


class FakeR:
    def __init__(self): self.h, self.events = {}, []
    def hgetall(self, k): return dict(self.h.get(k, {}))
    def hget(self, k, f): return self.h.get(k, {}).get(f)
    def hset(self, k, mapping): self.h.setdefault(k, {}).update(mapping)
    def persist(self, k): pass
    def scan_iter(self, pat): return [k for k in self.h if k.startswith(pat.rstrip("*"))]
    def xadd(self, stream, body, **kw): self.events.append(body)


def thread(resolved, *authors):
    return {"isResolved": resolved, "comments": {"nodes": [{"author": {"login": a}} for a in authors[:1]]}}


def pr(n, threads=(), more=False, mergeable="MERGEABLE"):
    return {"number": n, "title": "t", "headRefOid": "a" * 40, "mergeable": mergeable,
            "reviewThreads": {"pageInfo": {"hasNextPage": more}, "nodes": list(threads)},
            "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "PENDING"}}}]}}


class Threads(unittest.TestCase):
    def poll(self, p):
        r = FakeR()
        LG.update_pr(r, p)
        return r, r.hgetall(f"lg:pr:{p['number']}")

    def test_query_asks_for_both_fields(self):
        self.assertIn("mergeable", LG.QUERY)
        self.assertIn("reviewThreads(first:100){pageInfo{hasNextPage}", LG.QUERY)
        self.assertEqual(LG.QUERY.count("pullRequests("), 1)

    def test_counts_unresolved_and_coderabbit(self):
        _, d = self.poll(pr(1, [thread(False, "coderabbitai"), thread(False, "alice"), thread(True, "coderabbitai")]))
        self.assertEqual((d["threads"], d["threads_coderabbit"], d["mergeable"]), ("2", "1", "MERGEABLE"))

    def test_over_100_is_stored_as_100_plus(self):
        _, d = self.poll(pr(2, [thread(False, "bob")], more=True))
        self.assertEqual(d["threads"], "100+")

    def test_row_shows_threads_and_conflict(self):
        r, d = self.poll(pr(3, [thread(False, "coderabbitai")], mergeable="CONFLICTING"))
        line = LG.row(r, "3", d)
        self.assertIn("threads=1(cr1)", line)
        self.assertIn("conflict", line)

    def test_clean_row_has_neither(self):
        r, d = self.poll(pr(4))
        self.assertNotIn("threads=", LG.row(r, "4", d))
        self.assertNotIn("conflict", LG.row(r, "4", d))


if __name__ == "__main__":
    unittest.main()


class ThreadAfterSignature(unittest.TestCase):
    """#179: a thread that appears on an approved head after signing is reported as soon as the poll sees it, and the
    stored `threads=` count follows every poll (it showed threads=1(cr1) after the thread was resolved)."""
    def setUp(self):
        self._as = LG.AS
        LG.AS = "poller"
        self.addCleanup(setattr, LG, "AS", self._as)
        self.r = FakeR()

    def poll(self, *threads):
        LG.update_pr(self.r, pr(9, list(threads)))
        return self.r.hgetall("lg:pr:9")

    def sign(self):
        self.r.hset("lg:pr:9", mapping={"review_verdict": "approve", "review_sha": "a" * 40, "reviewer": "signer-1"})

    def threads_events(self):
        return [e for e in self.r.events if e["type"] == "pr.threads"]

    def test_a_thread_opened_after_the_signature_is_reported_to_the_signer(self):
        self.poll()
        self.sign()
        self.poll()
        self.assertEqual(self.threads_events(), [])
        self.poll(thread(False, "coderabbitai"))
        (e,) = self.threads_events()
        self.assertEqual((e["pr"], e["threads"], e["coderabbit"], e["signer"]), ("9", "1", "1", "signer-1"))

    def test_the_same_thread_is_reported_once_and_a_second_one_again(self):
        self.poll()
        self.sign()
        self.poll(thread(False, "coderabbitai"))
        self.poll(thread(False, "coderabbitai"))
        self.assertEqual(len(self.threads_events()), 1)
        self.poll(thread(False, "coderabbitai"), thread(False, "alice"))
        self.assertEqual([e["threads"] for e in self.threads_events()], ["1", "2"])

    def test_an_unsigned_pr_has_no_signer_to_tell(self):
        self.poll()
        self.poll(thread(False, "coderabbitai"))
        self.assertEqual(self.threads_events(), [])

    def test_the_count_follows_a_resolved_thread_on_the_next_poll(self):
        self.poll()
        self.assertEqual(self.poll(thread(False, "coderabbitai"))["threads"], "1")
        d = self.poll(thread(True, "coderabbitai"))
        self.assertEqual((d["threads"], d["threads_coderabbit"]), ("0", "0"))
