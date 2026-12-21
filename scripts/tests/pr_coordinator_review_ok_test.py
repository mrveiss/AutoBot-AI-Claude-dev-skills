"""#162: review_ok / _prefetch_review verdicts and the ledger carry write, behaviourally. The gh-backed checks
(clean_merge_carry, review_carries) and the ledger call (sh_rc) are stubbed; try_carry itself runs."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("pr_coordinator_rok", str(SCRIPTS / "pr-coordinator"))
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_rok", loader))
loader.exec_module(PC)

OLD, HEAD, MAIN, CARRIED = "a" * 40, "b" * 40, "c" * 40, "d" * 40


def approve(sha=OLD, **extra):
    return {"review_verdict": "approve", "review_sha": sha, **extra}


class ReviewOkTest(unittest.TestCase):
    def setUp(self):
        PC._REVIEW_MEMO.clear()
        self.addCleanup(PC._REVIEW_MEMO.clear)
        self.writes = []
        self.carry = mock.Mock(return_value=MAIN)
        self.same_patch = mock.Mock(return_value=False)
        for name, val in (("clean_merge_carry", self.carry), ("review_carries", self.same_patch),
                          ("sh_rc", lambda *a, **kw: (self.writes.append(a), (0, "", ""))[1]), ("DRY", False)):
            p = mock.patch.object(PC, name, val)
            p.start()
            self.addCleanup(p.stop)

    def ok(self, rv, n=1):
        return PC.review_ok(n, {"headRefOid": HEAD}, rv)

    def test_approve_at_head_is_true_without_any_check(self):
        self.assertTrue(self.ok(approve(HEAD)))
        self.carry.assert_not_called()
        self.same_patch.assert_not_called()
        self.assertEqual(self.writes, [])

    def test_older_head_with_the_carry_accepted_writes_once(self):
        self.assertTrue(self.ok(approve()))
        self.carry.assert_called_once_with(OLD, HEAD, 1)
        self.same_patch.assert_not_called()
        self.assertTrue(self.ok(approve()))                      # memoised: no second check, no second write
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.writes[0][1:], ("--as", PC.ME, "carry", "1", OLD, HEAD, MAIN))

    def test_older_head_with_the_carry_refused_is_false_without_a_write(self):
        self.carry.return_value = ""
        self.assertFalse(self.ok(approve()))
        self.carry.assert_called_once_with(OLD, HEAD, 1)
        self.same_patch.assert_called_once_with(OLD, HEAD, 1)
        self.assertEqual(self.writes, [])

    def test_older_head_with_an_unchanged_patch_is_true_without_a_write(self):
        self.carry.return_value = ""
        self.same_patch.return_value = True
        self.assertTrue(self.ok(approve()))
        self.same_patch.assert_called_once_with(OLD, HEAD, 1)
        self.assertEqual(self.writes, [])

    def test_carried_sha_is_what_the_carry_check_and_the_write_use(self):
        self.assertTrue(self.ok(approve(carried_sha=CARRIED)))
        self.carry.assert_called_once_with(CARRIED, HEAD, 1)
        self.assertEqual(self.writes[0][1:], ("--as", PC.ME, "carry", "1", CARRIED, HEAD, MAIN))

    def test_a_refused_ledger_carry_falls_back_to_the_patch_check(self):
        PC.sh_rc = lambda *a, **kw: (self.writes.append(a), (1, "", "refused"))[1]
        self.assertFalse(self.ok(approve()))                     # fallback says no: False
        self.assertEqual(len(self.writes), 1)
        self.same_patch.assert_called_once_with(OLD, HEAD, 1)
        PC._REVIEW_MEMO.clear()
        self.same_patch.return_value = True
        self.assertTrue(self.ok(approve()))                      # fallback says yes: True, the write still refused
        self.assertEqual(len(self.writes), 2)

    def test_blocked_and_missing_verdicts_are_false_and_never_check(self):
        self.assertFalse(self.ok({"review_verdict": "blocked", "review_sha": HEAD}))
        self.assertFalse(self.ok({}))
        self.carry.assert_not_called()
        self.assertEqual(self.writes, [])


class PrefetchReviewTest(unittest.TestCase):
    def setUp(self):
        self.carry = mock.patch.object(PC, "clean_merge_carry", return_value="")
        self.same = mock.patch.object(PC, "review_carries", return_value=False)
        self.carry_m, self.same_m = self.carry.start(), self.same.start()
        self.addCleanup(self.carry.stop)
        self.addCleanup(self.same.stop)

    def pre(self, rv):
        return PC._prefetch_review({"headRefOid": HEAD, "number": 5}, rv)

    def test_verdicts(self):
        self.assertTrue(self.pre(approve(HEAD)))
        self.assertFalse(self.pre({"review_verdict": "blocked", "review_sha": HEAD}))
        self.assertFalse(self.pre({}))
        self.carry_m.assert_not_called()

    def test_older_head_follows_the_carry_checks_and_never_writes(self):
        self.assertFalse(self.pre(approve()))
        self.carry_m.assert_called_once_with(OLD, HEAD, 5)
        self.same_m.assert_called_once_with(OLD, HEAD, 5)
        self.carry_m.return_value = MAIN
        self.assertTrue(self.pre(approve()))
        self.carry_m.return_value = ""
        self.same_m.return_value = True
        self.assertTrue(self.pre(approve()))

    def test_carried_sha_is_the_approved_sha_for_the_carry_check_only(self):
        self.carry_m.return_value = MAIN
        self.assertTrue(self.pre(approve(carried_sha=CARRIED)))
        self.carry_m.assert_called_once_with(CARRIED, HEAD, 5)
        self.carry_m.return_value = ""
        self.pre(approve(carried_sha=CARRIED))
        self.same_m.assert_called_with(OLD, HEAD, 5)             # the patch check keeps the reviewed sha


if __name__ == "__main__":
    unittest.main()
