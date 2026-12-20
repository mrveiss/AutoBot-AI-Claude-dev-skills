"""Over-cap slot trim of scripts/pr-coordinator keeps holds in landing priority, not dict order (#110)."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_slot_trim", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_slot_trim", loader))
loader.exec_module(PC)


def pr(n, *labels):
    return {"number": n, "headRefOid": f"{n:040d}", "labels": {"nodes": [{"name": l} for l in labels]}}


FIFO = {"reason": "FIFO slot (pr-coordinator)"}


class SlotTrim(unittest.TestCase):
    def setUp(self):
        self.orig = PC.PREFLIGHT
        PC.PREFLIGHT = True
        self.addCleanup(setattr, PC, "PREFLIGHT", self.orig)

    def trim(self, prs, held, room, seen=None):
        return PC.trim_slots(list(held), room, prs, held, seen or {})

    def test_fifo_by_arrival_not_dict_order(self):
        held = {30: FIFO, 20: FIFO, 10: FIFO, 40: FIFO}
        got = self.trim([pr(n) for n in held], held, 2)
        self.assertEqual(got, [10, 20])

    def test_ci_process_first(self):
        held = {10: FIFO, 20: FIFO, 30: FIFO, 40: FIFO}
        held[40] = {"reason": "[ci] FIFO slot, fix"}
        prs = [pr(10), pr(20), pr(30, "infrastructure"), pr(40)]
        self.assertEqual(self.trim(prs, held, 2), [30, 40])

    def test_explicit_reason_above_fifo(self):
        held = {10: FIFO, 20: {"reason": "owner priority"}, 30: FIFO}
        self.assertEqual(self.trim([pr(n) for n in held], held, 2), [20, 10])

    def test_bare_ci_substring_is_not_ci_tier(self):   # #112
        held = {10: FIFO, 20: {"reason": "FIFO slot, CI fix"}}
        self.assertEqual(self.trim([pr(10), pr(20)], held, 1), [10])

    def test_inprogress_preflight_kept_over_lower_priority(self):
        held = {10: FIFO, 20: FIFO, 30: FIFO}
        seen = {f"30:preflight:{30:040d}": 1}
        self.assertEqual(self.trim([pr(n) for n in held], held, 1, seen), [30])

    def test_room_zero_and_missing_pr(self):
        held = {10: FIFO}
        self.assertEqual(self.trim([pr(10)], held, 0), [])
        self.assertEqual(self.trim([], held, 3), [])


if __name__ == "__main__":
    unittest.main()
