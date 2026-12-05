"""CI slot width of scripts/pr-coordinator: PR_COORDINATOR_WIDTH validation and one-slot admission (owner 2026-12-05)."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_width", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_width", loader))
loader.exec_module(PC)


class Width(unittest.TestCase):
    def test_default_is_one(self):
        self.assertEqual(PC.WIDTH, 1)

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

    def test_pin_waiting_listed_pr_still_blocks_unlisted(self):
        self.assertEqual(PC.apply_order([22375], [22380, 22400], waiting=[22400]), [])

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
        with self.assertRaises(SystemExit):
            PC.load_order(d / "order.json")


if __name__ == "__main__":
    unittest.main()
