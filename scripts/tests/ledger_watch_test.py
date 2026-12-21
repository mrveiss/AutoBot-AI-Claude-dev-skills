"""ledger watch (#276): a saved per-name cursor (`lg:cursor:<name>`), advanced only after the print, so events raised
between watches are shown, a watch killed mid-batch re-prints, and MAXLEN trimming past the cursor is reported."""
import contextlib, importlib.machinery, importlib.util, io, types, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "ledger")
loader = importlib.machinery.SourceFileLoader("ledger_watch_under_test", PATH)
LG = importlib.util.module_from_spec(importlib.util.spec_from_loader("ledger_watch_under_test", loader))
loader.exec_module(LG)


class Stop(Exception):
    pass


class FakeR:
    def __init__(self):
        self.h, self.entries, self.added, self.n = {}, [], 0, 0
    def add(self, **body):
        self.n += 1; self.added += 1
        self.entries.append((f"{self.n}-0", dict(body, ts="1")))
    def trim(self, keep):
        self.entries = self.entries[-keep:]
    def hgetall(self, k): return dict(self.h.get(k, {}))
    def hset(self, k, mapping): self.h.setdefault(k, {}).update({a: str(b) for a, b in mapping.items()})
    def scan_iter(self, pat): return []
    def xinfo_stream(self, s): return {"entries-added": self.added, "length": len(self.entries)}
    def xrange(self, s, min="-", max="+", count=None):
        out = self.entries
        if min.startswith("("):
            out = [x for x in out if self._k(x[0]) > self._k(min[1:])]
        return out[:count] if count else out
    @staticmethod
    def _k(i): return int(i.split("-")[0])
    def xread(self, streams, block=0, count=None):
        last = streams[LG.STREAM]
        if last == "$":
            raise Stop()
        got = [x for x in self.entries if self._k(x[0]) > self._k(last)]
        if not got:
            raise Stop()
        return [(LG.STREAM, got)]


def run(r, name="me"):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            LG.cmd_watch(r, types.SimpleNamespace(for_=name))
        except Stop:
            pass
    return out.getvalue()


class Watch(unittest.TestCase):
    def setUp(self):
        self.r = FakeR()
        self._p = LG.relevant
        LG.relevant = lambda e, name, prs: True
        self.addCleanup(setattr, LG, "relevant", self._p)

    def test_first_run_says_it_starts_from_now(self):
        self.assertIn("watching from now", run(self.r))

    def test_event_raised_between_watches_is_printed_on_restart(self):
        self.r.add(type="hold", by="x"); run(self.r)
        self.r.h[LG.CURSOR_PREFIX + "me"] = {"id": "1-0", "pos": "1"}
        self.r.add(type="review", by="x")
        out = run(self.r)
        self.assertIn("review", out); self.assertNotIn("hold", out)
        self.assertEqual(self.r.h[LG.CURSOR_PREFIX + "me"]["id"], "2-0")

    def test_watch_killed_before_print_reprints_the_event(self):
        self.r.h[LG.CURSOR_PREFIX + "me"] = {"id": "0-0", "pos": "0"}
        self.r.add(type="takeover", by="x")
        real = LG.fmt
        LG.fmt = lambda e: (_ for _ in ()).throw(KeyboardInterrupt())
        try:
            with self.assertRaises(KeyboardInterrupt):
                run(self.r)
        finally:
            LG.fmt = real
        self.assertEqual(self.r.h[LG.CURSOR_PREFIX + "me"]["id"], "0-0")
        self.assertIn("takeover", run(self.r))

    def test_trim_past_cursor_is_reported(self):
        for _ in range(5):
            self.r.add(type="e", by="x")
        self.r.h[LG.CURSOR_PREFIX + "me"] = {"id": "1-0", "pos": "1"}
        self.r.trim(2)
        self.assertIn("2 events trimmed since last watch", run(self.r))

    def test_no_note_when_cursor_still_in_stream(self):
        for _ in range(3):
            self.r.add(type="e", by="x")
        self.r.h[LG.CURSOR_PREFIX + "me"] = {"id": "1-0", "pos": "1"}
        self.assertNotIn("trimmed", run(self.r))


if __name__ == "__main__":
    unittest.main()
