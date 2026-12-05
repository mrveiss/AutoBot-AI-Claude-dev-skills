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


if __name__ == "__main__":
    unittest.main()
