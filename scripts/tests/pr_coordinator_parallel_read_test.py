"""pr-coordinator #117: the per-PR gh reads run in a bounded pool, every write stays serial and ordered, one failed
read degrades that PR for the tick (never exits it), and the summary line carries the wall time and gh call count."""
import importlib.machinery, importlib.util, io, threading, time, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_parallel", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_parallel", loader))
loader.exec_module(PC)

SHAS = {n: f"{n:040x}" for n in range(1, 13)}


class FakeR:
    """Redis stand-in: even PRs are approved at their head; odd ones at an older head, so review_ok has to read."""
    def hgetall(self, key):
        if not key.startswith("lg:pr:"):
            return {}
        n = int(key.rsplit(":", 1)[1])
        return {"review_verdict": "approve", "review_sha": SHAS[n] if n % 2 == 0 else "f" * 40}

    def exists(self, key):
        return False

    def hget(self, key, field):
        return None


class FakeLedger:
    def alive(self, r, name):
        return "unknown"


def pr(n, **kw):
    base = {"number": n, "title": f"t{n}", "body": "", "createdAt": "2026-11-01T00:00:00Z", "isDraft": False,
            "mergeable": "MERGEABLE", "changedFiles": 3, "headRefName": f"issue-{n}", "headRefOid": SHAS[n],
            "baseRefName": "main", "labels": {"nodes": []}, "commits": {"nodes": []}, "reviewThreads": {"nodes": []},
            "isCrossRepository": False, "mergeStateStatus": "CLEAN"}
    return {**base, **kw}


class Harness(unittest.TestCase):
    """Patches only the leaf gh reads; counts them so serial and pooled runs can be compared call for call."""

    def setUp(self):
        self.calls, self.lock = [], threading.Lock()
        self.saved = {k: getattr(PC, k) for k in ("_clean_merge_carry", "_review_carries", "_head_is_exempt",
                                                   "_fork_runs_raw", "DRY", "LOW_QUOTA", "READ_WORKERS")}
        self.addCleanup(lambda: [setattr(PC, k, v) for k, v in self.saved.items()])
        PC.DRY, PC.LOW_QUOTA = True, False
        PC._REDIS[:] = [FakeR()]
        self.addCleanup(lambda: PC._REDIS.clear())
        PC._clean_merge_carry = lambda a, h, pr=None: self.read("carry", h) or ""
        PC._review_carries = lambda s, h, pr=None: self.read("same", h) or int(h, 16) % 4 == 1
        PC._head_is_exempt = lambda p: self.read("exempt", p["headRefOid"]) or True
        PC._fork_runs_raw = lambda p: bool(self.read("fork", p["headRefOid"]))

    def read(self, kind, head):
        time.sleep(0.004 * (13 - int(head, 16)))          # earlier PRs are slower: completion order != PR order
        with self.lock:
            self.calls.append((kind, head))
        return None

    def tick(self, prs, workers, prefetch=True):
        PC.READ_WORKERS = workers
        PC.TICK.clear()
        PC._REVIEW_MEMO.clear()
        self.calls.clear()
        seen, log, attention, eligible = {}, [], [], []
        ctx = ({}, {p["number"] for p in prs})
        with mock.patch.object(PC, "ledger_mod", return_value=FakeLedger()):
            if prefetch:
                PC.prefetch_reads(prs, FakeR(), ctx[0], ctx[1], seen, log)
            for p in prs:
                PC.guarded_pr_pass(p, FakeR(), FakeLedger(), ctx, seen, log, attention, eligible)
        return seen, log, attention, eligible


class SameRowsAsSerial(Harness):
    def rows(self, workers, prefetch=True):
        prs = [pr(n, body="no proof table here") for n in range(1, 13)]
        _, log, attention, eligible = self.tick(prs, workers, prefetch)
        return [(p["number"], p["why"], p["red"], p["owner"]) for p in prs], eligible, log, sorted(self.calls)

    def test_pooled_rows_and_read_calls_equal_the_serial_path(self):
        serial, pooled = self.rows(1, prefetch=False), self.rows(8)
        self.assertEqual(serial, pooled)
        self.assertTrue(pooled[3], "the mocked PR set must exercise the review reads")

    def test_read_map_keeps_item_order_whatever_the_completion_order(self):
        PC.READ_WORKERS = 8
        got = PC.read_map(lambda i: (time.sleep(0.01 * (10 - i)), i)[1], range(10))
        self.assertEqual(got, list(range(10)))


class WritesStaySerialAndOrdered(Harness):
    def test_eligible_and_pages_follow_pr_order_not_read_completion_order(self):
        prs = [pr(n, mergeable="CONFLICTING" if n % 3 == 0 else "MERGEABLE") for n in range(1, 13)]
        _, _, attention, eligible = self.tick(prs, 8)
        self.assertEqual(eligible, [n for n in range(1, 13) if n % 3 and (n % 2 == 0 or n % 4 == 1)])
        self.assertEqual([a["pr"] for a in attention], [3, 6, 7, 9, 11, 12])   # conflicts and stale reviews, PR order

    def test_workers_never_run_the_serial_pass(self):
        threads = set()
        with mock.patch.object(PC, "_pr_pass", lambda *a, **k: threads.add(threading.get_ident())):
            self.tick([pr(n) for n in range(1, 6)], 8)
        self.assertEqual(threads, {threading.get_ident()})


class OneFailedReadDegradesOnlyThatPr(Harness):
    def failing(self, exc):
        def boom(a, h, pr=None):
            if h == SHAS[3]:
                raise exc
            return ""
        PC._clean_merge_carry = boom

    def test_truncated_gh_read_marks_the_pr_unreadable_and_the_tick_goes_on(self):
        self.failing(SystemExit("gh failed: unexpected end of JSON input"))
        prs = [pr(n) for n in range(1, 7)]
        _, log, _, eligible = self.tick(prs, 8)
        bad = prs[2]
        self.assertEqual(bad["why"], PC.UNREADABLE_WHY)
        self.assertNotIn(3, eligible)
        self.assertEqual(eligible, [1, 2, 4, 5, 6])
        self.assertTrue(any(line.startswith("#3: unreadable this tick, skipped") and "unexpected end of JSON" in line
                            for line in log), log)

    def test_a_failure_in_the_serial_pass_is_contained_too(self):
        prs = [pr(n) for n in range(1, 5)]
        real = PC.admission_why

        def torn(p, *a):
            if p["number"] == 2:
                raise ValueError("torn tsv")
            return real(p, *a)
        PC.admission_why = torn
        self.addCleanup(lambda: setattr(PC, "admission_why", real))
        _, log, _, eligible = self.tick(prs, 1)
        self.assertEqual(eligible, [1, 4])
        self.assertTrue(any("#2: unreadable" in line for line in log))

    def test_a_rate_limit_exit_still_reaches_the_degraded_tick(self):
        self.failing(SystemExit("gh failed: API rate limit exceeded"))
        with self.assertRaises(SystemExit):
            self.tick([pr(n) for n in range(1, 7)], 8)

    def test_a_failed_detail_chunk_is_retried_per_pr_and_only_the_bad_one_is_dropped(self):
        chunk = [(pr(n), True, True) for n in (1, 2, 3)]

        def gql(query, **kw):
            if "pullRequest(number:2)" in query or query.count("pullRequest(") > 1:
                raise SystemExit("gh failed: unexpected end of JSON input")
            num = query.split("pullRequest(number:")[1].split(")")[0]
            return {"repository": {f"p{num}": {"x": num}}}
        with mock.patch.object(PC, "gql", gql):
            data = PC._fetch_chunk(chunk)
        self.assertEqual(sorted(data), ["p1", "p3"])
        self.assertEqual(chunk[1][0].get("unreadable", "")[:10], "SystemExit")
        self.assertNotIn("unreadable", chunk[0][0])


class SummaryLine(unittest.TestCase):
    def test_print_tick_reports_wall_time_and_gh_call_count(self):
        PC.tick_clock_start()
        PC.count_call(("gh", "api", "x"))
        PC.count_call(("git", "fetch"))              # not a gh call
        out = io.StringIO()
        with redirect_stdout(out):
            PC.print_tick([1], [1, 2], [pr(1), pr(2)], [])
        first = out.getvalue().splitlines()[0]
        self.assertRegex(first, r"^slots=\[1\] eligible=2 open=2 dry=\w+ wall=\d+\.\ds api_calls=1$")

    def test_call_counter_is_thread_safe(self):
        PC.tick_clock_start()
        PC.read_map(lambda i: PC.count_call(("gh",)), range(400))
        self.assertEqual(PC.API_CALLS["n"], 400)


if __name__ == "__main__":
    unittest.main()
