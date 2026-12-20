"""pr-coordinator order.json (#95): the page memory clears once the file is valid again, an invalid or unreadable file
gives every eligible PR a reason and leaves `prs` otherwise untouched, a deps cycle terminates, a closed dependency is
never placed."""
import importlib.machinery, importlib.util, json, tempfile, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_order", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_order", loader))
loader.exec_module(PC)


class OrderPhase(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.path = self.d / "order.json"
        self.prs = [{"number": 1, "why": ""}, {"number": 2, "why": ""}]
        self.log, self.att, self.seen = [], [], {}

    def phase(self, eligible=(1, 2)):
        return PC.order_phase(self.prs, list(eligible), self.path, {}, set(), self.log, self.att, self.seen)

    def test_repair_then_same_breakage_pages_again(self):
        self.path.write_text("[1,", encoding="utf-8")
        self.phase()
        self.path.write_text(json.dumps([1]), encoding="utf-8")
        self.phase()
        self.assertEqual([k for k in self.seen if k.startswith("order-invalid:")], [])
        self.path.write_text("[1,", encoding="utf-8")
        self.phase()
        self.assertEqual(len(self.att), 2)

    def test_invalid_file_gives_eligible_prs_a_reason(self):
        self.path.write_text("[1,", encoding="utf-8")
        self.assertEqual(self.phase(eligible=(1,)), ([], []))
        self.assertEqual([p["why"] for p in self.prs], [PC.ORDER_INVALID_WHY, ""])

    def test_unreadable_file_pages_instead_of_halting_the_tick(self):
        self.path.mkdir()   # read_text on a directory raises OSError
        self.assertEqual(self.phase(), ([], []))
        self.assertEqual(self.att[0]["kind"], "order-invalid")

    def test_valid_file_leaves_prs_unchanged_when_nothing_is_held_back(self):
        self.path.write_text(json.dumps([1, 2]), encoding="utf-8")
        self.assertEqual(self.phase()[0], [1, 2])
        self.assertEqual([p["why"] for p in self.prs], ["", ""])

    def test_deps_cycle_terminates(self):
        self.assertEqual(PC.apply_order([1, 2], [1, 2], deps={"1": [2], "2": [1]}, open_now=[1, 2]), [2, 1])

    def test_closed_dependency_is_not_placed(self):
        self.assertEqual(PC.apply_order([2], [2], deps={"2": [9]}, open_now=[2]), [2])


if __name__ == "__main__":
    unittest.main()
