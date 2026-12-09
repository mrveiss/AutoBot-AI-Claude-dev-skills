"""ledger poll: reviewThreads + mergeable ride the one GraphQL QUERY; update_pr stores threads / threads_coderabbit /
mergeable; row() shows them; `prs --attention` lists only PRs with threads or a conflict. No redis, no gh."""
import contextlib, importlib.machinery, importlib.util, io, types, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "ledger")
loader = importlib.machinery.SourceFileLoader("ledger_threads_under_test", PATH)
LG = importlib.util.module_from_spec(importlib.util.spec_from_loader("ledger_threads_under_test", loader))
loader.exec_module(LG)


class FakeR:
    def __init__(self): self.h = {}
    def hgetall(self, k): return dict(self.h.get(k, {}))
    def hget(self, k, f): return self.h.get(k, {}).get(f)
    def hset(self, k, mapping): self.h.setdefault(k, {}).update(mapping)
    def persist(self, k): pass
    def scan_iter(self, pat): return [k for k in self.h if k.startswith(pat.rstrip("*"))]
    def xadd(self, *a, **kw): pass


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

    def test_attention_lists_only_threads_or_conflict(self):
        r = FakeR()
        for p in (pr(1), pr(2, [thread(False, "x")]), pr(3, mergeable="CONFLICTING"), pr(4, [thread(True, "x")])):
            LG.update_pr(r, p)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            LG.cmd_prs(r, types.SimpleNamespace(all=False, batch=None, owner=None, attention=True))
        text = out.getvalue()
        self.assertIn("#2 ", text); self.assertIn("#3 ", text)
        self.assertNotIn("#1 ", text); self.assertNotIn("#4 ", text)


if __name__ == "__main__":
    unittest.main()
