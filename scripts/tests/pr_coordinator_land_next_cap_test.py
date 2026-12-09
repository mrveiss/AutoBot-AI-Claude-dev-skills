"""`land-next` marks only the next stack (dev-skills #129, owner 2026-12-09): the first STACK_MAX slot PRs in landing
order; the label is removed from every other PR, paced per tick."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_lncap", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_lncap", loader))
loader.exec_module(PC)


def pr(n, labeled):
    return {"number": n, "labels": {"nodes": [{"name": "land-next"}] if labeled else []}}


class Cap(unittest.TestCase):
    def setUp(self):
        PC.TICK.clear()
        self.edits = []
        for k, v in dict(DRY=False, sh=lambda *a, **k: self.edits.append((a[3], a[6])) or "").items():
            m = mock.patch.object(PC, k, v)
            m.start()
            self.addCleanup(m.stop)
        self.addCleanup(PC.TICK.clear)

    def test_91_labeled_become_stack_max_in_landing_order(self):
        prs = [pr(n, True) for n in range(1, 92)]
        slots = list(range(1, 92))
        order = [50, 40, 30]                       # order.json puts these first, then lower PR number
        with mock.patch.object(PC, "LABEL_EDITS_PER_TICK", 1000):   # unpaced here: before 91, after 8
            PC.sync_land_next_labels(prs, slots, order, set(), [])
        removed = {int(e[0]) for e in self.edits if e[1] == "--remove-label"}
        kept = set(range(1, 92)) - removed
        self.assertEqual(kept, {50, 40, 30, 1, 2, 3, 4, 5})  # 3 ordered + 5 lowest = 8
        self.assertEqual(len(kept), PC.STACK_MAX)
        self.assertEqual(len(removed), 83)

    def test_adds_missing_member_and_skips_unpark_failed(self):
        prs = [pr(1, False), pr(2, False), pr(3, True)]
        PC.sync_land_next_labels(prs, [1, 2, 3], [], {1}, [])
        self.assertEqual(sorted((e[1], e[0]) for e in self.edits), [("--add-label", "2")])

    def test_removals_are_paced_per_tick(self):
        prs = [pr(n, True) for n in range(1, 61)]
        with mock.patch.object(PC, "LABEL_EDITS_PER_TICK", 20):
            PC.sync_land_next_labels(prs, [], [], set(), [])
        self.assertEqual(len(self.edits), 20)
        PC.TICK.clear()                            # next tick continues
        with mock.patch.object(PC, "LABEL_EDITS_PER_TICK", 20):
            PC.sync_land_next_labels(prs, [], [], set(), [])
        self.assertEqual(len(self.edits), 40)


if __name__ == "__main__":
    unittest.main()
