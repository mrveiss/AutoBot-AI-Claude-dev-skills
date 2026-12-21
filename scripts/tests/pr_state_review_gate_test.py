"""#162: the pure review / mergeable definitions live in pr_state; review_ok and stack-land admission use them."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


PS = load("pr_state_gate", "pr_state.py")
HEAD = "a" * 40


class ReviewGateTest(unittest.TestCase):
    def test_no_verdict_or_blocked_is_no(self):
        self.assertEqual(PS.review_gate({}, HEAD), "no")
        self.assertEqual(PS.review_gate({"review_verdict": "blocked", "review_sha": "aaaa"}, HEAD), "no")

    def test_approve_covering_head_is_approved(self):
        self.assertEqual(PS.review_gate({"review_verdict": "approve", "review_sha": "aaaa"}, HEAD), "approved")
        carried = {"review_verdict": "approve", "review_sha": "bbbb", "carried_sha": "aaaa"}
        self.assertEqual(PS.review_gate(carried, HEAD), "approved")

    def test_approve_at_older_head_needs_the_carry_check(self):
        self.assertEqual(PS.review_gate({"review_verdict": "approve", "review_sha": "bbbb"}, HEAD), "carry")


class MergeableTest(unittest.TestCase):
    def test_only_mergeable_text_is_mergeable(self):
        self.assertTrue(PS.mergeable({"mergeable": "MERGEABLE"}))
        for v in ("CONFLICTING", "UNKNOWN", "", None):
            self.assertFalse(PS.mergeable({"mergeable": v}))
        self.assertFalse(PS.mergeable({}))


class CallSitesTest(unittest.TestCase):
    def test_review_ok_and_admission_read_through_pr_state(self):
        pc = (SCRIPTS / "pr-coordinator").read_text(encoding="utf-8")
        sl = (SCRIPTS / "stack-land").read_text(encoding="utf-8")
        self.assertEqual(pc.count("PS.review_gate(rv, head)"), 2)       # review_ok and _prefetch_review
        self.assertIn("pc().PS.mergeable(f)", sl)
        self.assertNotIn('f["mergeable"] != "MERGEABLE"', sl)

    def test_ledger_conflict_cell_reads_pr_state_conflicting(self):
        lg = load("ledger_for_gate", "ledger")
        self.assertIn(" conflict", lg._thread_cell({"mergeable": "CONFLICTING"}))
        for v in ("MERGEABLE", "UNKNOWN", ""):
            self.assertNotIn("conflict", lg._thread_cell({"mergeable": v}))
        self.assertNotIn('== "CONFLICTING"', (SCRIPTS / "ledger").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
