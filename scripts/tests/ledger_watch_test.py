"""ledger watch (#276): a saved per-name cursor (`lg:cursor:<name>`), advanced only after the print, so events raised
between watches are shown, a watch killed mid-batch re-prints, and MAXLEN trimming past the cursor is reported."""
from redis.exceptions import ConnectionError as RedisConnectionError, ResponseError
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
        self.h, self.entries, self.added, self.n, self.old_server = {}, [], 0, 0, False
    def add(self, **body):
        self.n += 1; self.added += 1
        self.entries.append((f"{self.n}-0", dict(body, ts="1")))
    def trim(self, keep):
        self.entries = self.entries[-keep:]
    def recreate(self):
        self.entries, self.added, self.n = [], 0, 0
    def hgetall(self, k): return dict(self.h.get(k, {}))
    def hset(self, k, mapping): self.h.setdefault(k, {}).update({a: str(b) for a, b in mapping.items()})
    def scan_iter(self, pat): return []
    def pipeline(self): return Pipe(self)
    def xinfo_stream(self, s):
        if not self.n:
            raise ResponseError("no such key")
        info = {"length": len(self.entries), "last-generated-id": f"{self.n}-0"}
        return info if self.old_server else dict(info, **{"entries-added": self.added})
    def xrange(self, s, min="-", max="+", count=None):
        out = self.entries
        if min.startswith("("):
            out = [x for x in out if self._k(x[0]) > self._k(min[1:])]
        return out[:count] if count else out
    @staticmethod
    def _k(i): return int(i.split("-")[0])
    def xread(self, streams, block=0, count=None):
        last = streams[LG.STREAM]
        assert last != "$", "a watch must read from a concrete id"
        got = [x for x in self.entries if self._k(x[0]) > self._k(last)]
        if not got:
            raise Stop()
        return [(LG.STREAM, got)]


class Pipe:
    def __init__(self, r): self.r, self.ops = r, []
    def xrange(self, *a, **kw): self.ops.append(lambda: self.r.xrange(*a, **kw))
    def xinfo_stream(self, *a): self.ops.append(lambda: self.r.xinfo_stream(*a))
    def execute(self): return [op() for op in self.ops]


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

    def test_first_run_pins_the_last_id_so_a_kill_before_any_event_loses_nothing(self):
        self.r.add(type="old", by="x")
        run(self.r)                                   # first run: pins 1-0, then no event arrives and it stops
        self.assertEqual(self.r.h[LG.CURSOR_PREFIX + "me"]["id"], "1-0")
        self.r.add(type="between", by="x")
        self.assertIn("between", run(self.r)); self.assertNotIn("old", run(self.r))

    def test_unnamed_watch_keeps_no_cursor_and_starts_from_now(self):
        self.r.add(type="old", by="x")
        out = run(self.r, name=None)
        self.assertEqual((out, self.r.h), ("", {}))

    def test_stream_recreated_is_reported_as_reset_and_read_from_the_start(self):
        for _ in range(3):
            self.r.add(type="e", by="x")
        self.r.h[LG.CURSOR_PREFIX + "me"] = {"id": "3-0", "pos": "3"}
        self.r.recreate(); self.r.add(type="fresh", by="x")
        out = run(self.r)
        self.assertIn("stream reset", out); self.assertIn("fresh", out)

    def test_connection_error_propagates_and_does_not_reset_the_cursor(self):
        self.r.h[LG.CURSOR_PREFIX + "me"] = {"id": "3-0", "pos": "3"}
        def boom(s): raise RedisConnectionError("down")
        self.r.xinfo_stream = boom
        with self.assertRaises(RedisConnectionError):
            run(self.r)
        self.assertEqual(self.r.h[LG.CURSOR_PREFIX + "me"], {"id": "3-0", "pos": "3"})

    def test_stream_deleted_between_print_and_save_skips_the_save(self):
        self.r.add(type="e", by="x")
        self.r.h[LG.CURSOR_PREFIX + "me"] = {"id": "0-0", "pos": "0"}
        self.r.recreate()
        LG.save_cursor(self.r, "me", "1-0")
        self.assertEqual(self.r.h[LG.CURSOR_PREFIX + "me"]["id"], "0-0")

    def test_stream_deleted_is_reported_as_reset(self):
        self.r.h[LG.CURSOR_PREFIX + "me"] = {"id": "3-0", "pos": "3"}
        self.assertIn("stream reset", run(self.r))

    def test_single_trimmed_event_uses_singular_wording(self):
        for _ in range(4):
            self.r.add(type="e", by="x")
        self.r.h[LG.CURSOR_PREFIX + "me"] = {"id": "1-0", "pos": "1"}
        self.r.trim(1)
        self.assertIn("2 events trimmed", run(self.r))
        self.r.h[LG.CURSOR_PREFIX + "me"] = {"id": "2-0", "pos": "2"}
        self.assertIn("1 event trimmed since", run(self.r))

    def test_ids_compare_numerically_not_as_strings(self):
        self.assertLess(LG._id_key("9-0"), LG._id_key("10-0"))

    def test_server_without_entries_added_skips_the_count(self):
        self.r.old_server = True
        for _ in range(3):
            self.r.add(type="e", by="x")
        self.r.h[LG.CURSOR_PREFIX + "me"] = {"id": "1-0"}
        self.r.trim(1)
        out = run(self.r)
        self.assertIn("events trimmed since last watch", out); self.assertNotIn("2 events", out)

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
