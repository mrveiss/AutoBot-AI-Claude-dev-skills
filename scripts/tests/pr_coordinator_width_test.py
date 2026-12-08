"""CI slot width of scripts/pr-coordinator: PR_COORDINATOR_WIDTH validation, one-slot admission (owner 2026-12-05)."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_width", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_width", loader))
loader.exec_module(PC)


class Width(unittest.TestCase):
    def test_default_is_four(self):
        """Owner 2026-12-06: up to 4 READY PRs run CI early; landing stays strictly in order (pr-coordinator WIDTH)."""
        self.assertEqual(PC.WIDTH, 4)

    def test_valid_values(self):
        self.assertEqual(PC.slot_width("1"), 1)
        self.assertEqual(PC.slot_width("3"), 3)

    def test_invalid_values_rejected(self):
        for bad in ("0", "-1", "", "two", "1.5", None):
            with self.assertRaises(SystemExit, msg=repr(bad)):
                PC.slot_width(bad)

    def test_one_held_slot_admits_nothing(self):
        with mock.patch.object(PC, "WIDTH", 1):
            self.assertEqual(PC.admit_fifo([10], [11, 12]), [10])

    def test_freed_slot_admits_next_eligible(self):
        with mock.patch.object(PC, "WIDTH", 1):
            self.assertEqual(PC.admit_fifo([], [11, 12]), [11])

    def test_width_two_still_fills_two(self):
        self.assertEqual(PC.admit_fifo([], [11, 12, 13], 2), [11, 12])


class LandingOrder(unittest.TestCase):
    def test_listed_first_and_unlisted_held_back(self):
        self.assertEqual(PC.apply_order([22375, 22400, 22380], [22380, 22400]), [22380, 22400])
        with mock.patch.object(PC, "WIDTH", 1):
            self.assertEqual(PC.admit_fifo([], PC.apply_order([22375, 22400, 22380], [22400, 22380])), [22400])

    def test_absent_or_empty_is_arrival_fifo(self):
        self.assertEqual(PC.apply_order([22375, 22380, 22400], []), [22375, 22380, 22400])
        with mock.patch.object(PC, "WIDTH", 1):
            self.assertEqual(PC.admit_fifo([], PC.apply_order([22375, 22400], [])), [22375])

    def test_unlisted_pin_dependency_of_listed_pr_is_admitted(self):
        deps = {"22400": [22375]}
        self.assertEqual(PC.apply_order([22375, 22376], [22400], [22400], deps, [22375, 22376, 22400]), [22375])

    def test_transitive_unlisted_dependency_goes_before_first_dependent(self):
        deps = {"4": [3], "3": [2]}
        self.assertEqual(PC.apply_order([2, 3, 9], [4], [4], deps, [2, 3, 4, 9]), [2, 3])

    def test_unrelated_unlisted_still_blocked_while_listed_pin_waits(self):
        self.assertEqual(PC.apply_order([22375], [22400], waiting=[22400]), [])

    def test_unblocker_lane_ahead_of_order_and_never_dropped(self):
        self.assertEqual(PC.apply_order([5, 6, 7], [6], unblock=[7]), [7, 6])

    def test_land_order_follows_order_json_then_number(self):
        self.assertEqual(PC.land_order([3, 1, 2], [3]), [3, 1, 2])
        self.assertEqual(PC.land_order([3, 1, 2]), [1, 2, 3])

    def test_order_phase_invalid_json_admits_nothing_and_pages(self):
        import tempfile
        d = Path(tempfile.mkdtemp())
        (d / "order.json").write_text("[1,", encoding="utf-8")
        log, att, seen = [], [], {}
        out = PC.order_phase([{"number": 1, "why": ""}], [1], d / "order.json", {}, set(), log, att, seen)
        self.assertEqual(out, ([], []))
        self.assertEqual(att[0]["kind"], "order-invalid")
        PC.order_phase([{"number": 1, "why": ""}], [1], d / "order.json", {}, set(), log, att, seen)
        self.assertEqual(len(att), 1)

    def test_pinned_pr_never_jumps_its_pin(self):
        # 22400 is pinned to 22380 (not eligible while 22380 is open): only 22380 is offered, never 22400 first
        self.assertEqual(PC.apply_order([22380], [22400, 22380], waiting=[22400]), [22380])

    def test_unlisted_resume_once_no_listed_pr_is_open(self):
        self.assertEqual(PC.apply_order([22375, 22376], [22380]), [22375, 22376])

    def test_held_back_reason_names_the_order(self):
        why = PC.order_held_back([22375, 22380], [22380], [22380])
        self.assertEqual(why, {22375: "waits for landing order: not in order.json (ahead: #22380)"})

    def test_load_order(self):
        import json, tempfile
        d = Path(tempfile.mkdtemp())
        self.assertEqual(PC.load_order(d / "order.json"), [])
        (d / "order.json").write_text(json.dumps([3, 1]), encoding="utf-8")
        self.assertEqual(PC.load_order(d / "order.json"), [3, 1])
        (d / "order.json").write_text('{"a": 1}', encoding="utf-8")
        with self.assertRaises(ValueError):
            PC.load_order(d / "order.json")


if __name__ == "__main__":
    unittest.main()
