"""Per-tick cost of scripts/pr-coordinator follows what CHANGED: uncapped pre-flight width, the unchanged-slot skip,
sha-keyed memos and the aggregate slot-stuck page."""
import importlib.machinery, importlib.util, os, sys, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_tick_cost", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_tick_cost", loader))
loader.exec_module(PC)

H1, H2, M1, M2 = "a" * 40, "b" * 40, "c" * 40, "d" * 40


def pr(n, head=H1, active=1, **kw):
    return {"number": n, "headRefOid": head, "active": active, "title": "t", **kw}


class WidthParsing(unittest.TestCase):
    def test_all_is_uncapped(self):
        self.assertEqual(PC.preflight_width("all"), sys.maxsize)

    def test_int_caps(self):
        self.assertEqual(PC.preflight_width("12"), 12)

    def test_invalid_exits_loudly(self):
        for bad in ("ALL", "0", "-3", "", "many", "1.5"):
            with self.assertRaises(SystemExit, msg=repr(bad)) as cm:
                PC.preflight_width(bad)
            self.assertIn("PR_COORDINATOR_PREFLIGHT_WIDTH", str(cm.exception))

    def test_default_env_is_all(self):
        self.assertEqual(PC.PREFLIGHT_WIDTH, sys.maxsize)


class Uncapped(unittest.TestCase):
    def test_admit_fifo_with_maxsize_admits_every_eligible(self):
        got = PC.admit_fifo([5], list(range(10, 100)), width=sys.maxsize)
        self.assertEqual(got, [5] + list(range(10, 100)))

    def test_trim_slots_with_huge_room_keeps_all(self):
        prs = [{"number": n, "headRefOid": f"{n:040d}", "labels": {"nodes": []}} for n in range(1, 91)]
        held = {n: {"reason": "FIFO slot (pr-coordinator)"} for n in range(1, 91)}
        with mock.patch.object(PC, "PREFLIGHT", True):
            got = PC.trim_slots(list(held), sys.maxsize - 0, prs, held, {})
        self.assertEqual(sorted(got), list(range(1, 91)))


class SkipPredicate(unittest.TestCase):
    def setUp(self):
        PC.TICK.clear()
        PC.TICK["main"] = M1
        self.addCleanup(PC.TICK.clear)
        self.seen = {}

    def full(self, p):
        PC.record_tick(p["number"], p, self.seen)

    def test_unchanged_running_not_next_is_skipped(self):
        p = pr(7)
        self.full(p)
        self.assertTrue(PC.slot_unchanged(7, p, [3], self.seen))

    def test_head_change_processes(self):
        self.full(pr(7))
        self.assertFalse(PC.slot_unchanged(7, pr(7, head=H2), [3], self.seen))

    def test_main_change_processes(self):
        self.full(pr(7))
        PC.TICK["main"] = M2
        self.assertFalse(PC.slot_unchanged(7, pr(7), [3], self.seen))

    def test_run_completed_processes(self):
        self.full(pr(7))
        self.assertFalse(PC.slot_unchanged(7, pr(7, active=0), [3], self.seen))

    def test_next_to_land_always_processes(self):
        self.full(pr(7))
        self.assertFalse(PC.slot_unchanged(7, pr(7), [], self.seen))

    def test_never_recorded_processes(self):
        self.assertFalse(PC.slot_unchanged(7, pr(7), [3], self.seen))

    def test_unreadable_main_never_skips(self):
        self.full(pr(7))
        PC.TICK["main"] = ""
        self.assertFalse(PC.slot_unchanged(7, pr(7), [3], self.seen))

    def test_idle_pass_forgets_the_key(self):
        self.full(pr(7))
        self.full(pr(7, active=0))
        self.assertNotIn("7:tick-key", self.seen)

    def test_skip_makes_no_api_call(self):
        p, calls = pr(7), []
        self.full(p)
        with mock.patch.object(PC, "sh", side_effect=lambda *a, **k: calls.append(a) or ""), \
                mock.patch.object(PC, "_land_slot_full") as full:
            PC._land_slot(7, p, [3], set(), None, self.seen, [], [])
        self.assertEqual((calls, full.called), ([], False))


class Memos(unittest.TestCase):
    def setUp(self):
        PC.TICK.clear()
        PC.TICK["main"] = M1
        self.addCleanup(PC.TICK.clear)

    def test_compare_ahead_cached_per_head_and_main(self):
        seen = {}
        with mock.patch.object(PC, "sh", return_value="3") as sh:
            self.assertEqual(PC._compare_ahead(H1, seen), 3)
            self.assertEqual(PC._compare_ahead(H1, seen), 3)
            self.assertEqual(sh.call_count, 1)
            PC.TICK["main"] = M2
            PC._compare_ahead(H1, seen)
            self.assertEqual(sh.call_count, 2)

    def test_unreadable_compare_is_not_cached(self):
        seen = {}
        with mock.patch.object(PC, "sh", return_value=""):
            self.assertEqual(PC._compare_ahead(H1, seen), 0)
        self.assertEqual(seen, {})

    def test_dispatched_runs_cached_within_tick_only(self):
        with mock.patch.object(PC, "sh_rc", return_value=(0, "", "")) as rc:
            PC.dispatched_runs(H1)
            PC.dispatched_runs(H1)
            self.assertEqual(rc.call_count, 1)
            PC.TICK.clear()
            PC.dispatched_runs(H1)
            self.assertEqual(rc.call_count, 2)

    def test_carried_preflight_computed_once_per_head(self):
        seen = {}
        with mock.patch.object(PC, "PREFLIGHT", True), \
                mock.patch.object(PC, "carried_preflight", return_value="c" * 40) as cp:
            self.assertTrue(PC._carried_green(7, pr(7), seen, []))
            self.assertTrue(PC._carried_green(7, pr(7), seen, []))
            self.assertEqual(cp.call_count, 1)

    def test_prune_ages_out_memos(self):
        old = {"v": 1, "ts": 1}
        seen = {f"{H1}:ahead:{M1}": old, "7:tick-key": old, "7:behind:x:y": old}
        PC.prune_seen(seen, now=10 ** 9)
        self.assertEqual(seen, {})


class StuckAggregate(unittest.TestCase):
    def run_pages(self, count):
        prs = [pr(n, red=["x"]) for n in range(1, count + 1)]
        seen, log, att = {}, [], []
        PC.stuck_slot_pages(prs, list(range(1, count + 1)), seen, log, att, now=1000)
        PC.stuck_slot_pages(prs, list(range(1, count + 1)), seen, log, att, now=1000 + PC.STUCK_SLOT_SECS + 1)
        return att

    def test_at_threshold_pages_individually(self):
        att = self.run_pages(PC.STUCK_PAGE_MAX)
        self.assertEqual([a["kind"] for a in att], ["slot-stuck"] * PC.STUCK_PAGE_MAX)

    def test_over_threshold_is_one_aggregate(self):
        att = self.run_pages(PC.STUCK_PAGE_MAX + 1)
        self.assertEqual(len(att), 1)
        self.assertEqual((att[0]["kind"], att[0]["count"]), ("slot-stuck-batch", PC.STUCK_PAGE_MAX + 1))
        self.assertEqual(len(att[0]["prs"]), PC.STUCK_PAGE_MAX + 1)


if __name__ == "__main__":
    unittest.main()
