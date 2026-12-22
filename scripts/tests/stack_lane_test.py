"""stack-land lanes: a stack is built from ours PRs only or not-ours PRs only, so an ours stack always routes to
self-hosted runners. The first eligible candidate sets the lane; the other lane is DEFERRED, never dropped."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_lane", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_lane", loader))
loader.exec_module(SL)


class Lanes(unittest.TestCase):
    def plan(self, nums, not_ours, mx=8, flaky=(), forks=(), approved=None):
        def ours(prs):
            if prs[0] in flaky:
                return False, f"#{prs[0]}: pulls/{prs[0]} lookup failed or empty (rc 1)", True
            if prs[0] in not_ours:
                return False, "08aa20658 is not a 2-parent merge", False
            return True, "", False
        SL.LANE.clear()
        SL.OURS_MEMO.clear()
        out = io.StringIO()
        patches = dict(pr_facts=mock.Mock(side_effect=lambda n: {"headRefOid": f"{n:040d}", "isCrossRepository": n in forks}),
                       check_pr=mock.Mock(return_value=[]), behind_by=mock.Mock(return_value=0),
                       stack_ours_why=mock.Mock(side_effect=ours),
                       pc=mock.Mock(return_value=mock.Mock(fork_approved=mock.Mock(
                           side_effect=lambda n, h: (approved or {}).get(n) == h))))
        with mock.patch.multiple(SL, **patches), contextlib.redirect_stdout(out):
            ok, _ = SL.plan_prs(nums, mx, lanes=True)
        return [n for n, _ in ok], out.getvalue()

    def test_mixed_builds_ours_only_and_defers_the_rest(self):
        ok, out = self.plan([23289, 23418, 23435, 23457], {23435})
        self.assertEqual(ok, [23289, 23418, 23457])
        self.assertIn("DEFERRED #23435: not ours: 08aa20658 is not a 2-parent merge; rides an ours-free stack", out)

    def test_not_ours_first_gets_its_own_stack_not_starved(self):
        ok, out = self.plan([23435, 23289, 23418], {23435})
        self.assertEqual(ok, [23435])
        self.assertIn("DEFERRED #23289: ours, but this stack is hosted", out)

    def test_only_not_ours_left_builds_hosted(self):
        self.assertEqual(self.plan([23435], {23435})[0], [23435])

    def test_fork_head_is_skipped_before_the_lane_and_never_packed(self):
        ok, out = self.plan([23382, 23289, 23418], {23382}, forks={23382})
        self.assertEqual(ok, [23289, 23418])
        self.assertIn("fork-head #23382 skipped: needs mirror procedure (#295)", out)
        self.assertEqual(SL.LANE, [True])
        self.assertNotIn((23382, f"{23382:040d}"), SL.OURS_MEMO)

    def test_approved_fork_is_packed_but_not_ours_so_the_stack_is_hosted(self):
        """#299: approved at its current head = normal candidate; a head that moved off its approval stays skipped."""
        ok, out = self.plan([23382, 7, 23289], {23382}, forks={23382, 7}, approved={23382: f"{23382:040d}", 7: "0" * 40})
        self.assertEqual(ok, [23382])
        self.assertIn("fork-head #7 skipped: needs mirror procedure (#295)", out)
        self.assertNotIn("fork-head #23382", out)

    def test_external_pr_is_never_ours_so_its_stack_routes_hosted(self):
        """L3.8: stack_ours_why fails closed for a fork head, before any login lookup."""
        with mock.patch.object(SL, "pr_facts", return_value={"isCrossRepository": True}):
            ours, why, transient = SL.stack_ours_why([23382])
        self.assertEqual((ours, transient), (False, False))
        self.assertIn("L3.8", why)

    def test_lookup_error_never_sets_the_lane(self):
        ok, out = self.plan([5, 23289, 23418], set(), flaky={5})
        self.assertEqual(ok, [23289, 23418])
        self.assertIn("DEFERRED #5: ours lookup failed", out)
        self.assertEqual(SL.LANE, [True])
        self.assertNotIn((5, f"{5:040d}"), SL.OURS_MEMO)

    def test_permanent_empty_login_builds_hosted_and_is_never_deferred_twice(self):
        why = "#9: pulls/9 lookup failed or empty (rc 0)"
        with mock.patch.object(SL, "stack_ours_why", return_value=(False, why, False)):
            first = self.plan_with([9])
            second = self.plan_with([9], clear=False)
        self.assertEqual(first, [9])
        self.assertEqual(second, [9])

    def test_transient_only_when_gh_fails(self):
        for rc, out, transient in ((0, "", False), (1, "", True)):
            with mock.patch.object(SL, "gh_api", return_value=(rc, out, "")):
                ours, why, flag = SL.stack_ours_why([9])
            self.assertEqual((ours, bool(why), flag), (False, True, transient))

    def plan_with(self, nums, clear=True):
        if clear:
            SL.LANE.clear()
            SL.OURS_MEMO.clear()
        else:
            SL.LANE.clear()          # a later build: the lane is re-chosen, the memo (same head) is kept
        patches = dict(pr_facts=mock.Mock(side_effect=lambda n: {"headRefOid": f"{n:040d}"}),
                       check_pr=mock.Mock(return_value=[]), behind_by=mock.Mock(return_value=0))
        with mock.patch.multiple(SL, **patches), contextlib.redirect_stdout(io.StringIO()):
            return [n for n, _ in SL.plan_prs(nums, 8, lanes=True)[0]]

    def test_memo_is_keyed_on_the_head(self):
        calls = mock.Mock(return_value=(True, "", False))
        with mock.patch.object(SL, "stack_ours_why", calls):
            SL.OURS_MEMO.clear()
            SL.lane_clash(7, "a" * 40)
            SL.lane_clash(7, "a" * 40)
            SL.lane_clash(7, "b" * 40)
        self.assertEqual(calls.call_count, 2)

    def test_all_ours_unchanged(self):
        ok, out = self.plan([1, 2, 3], set())
        self.assertEqual(ok, [1, 2, 3])
        self.assertNotIn("DEFERRED", out)

    def test_lanes_off_by_default(self):
        with mock.patch.multiple(SL, pr_facts=mock.Mock(return_value={"headRefOid": "a" * 40}),
                                 check_pr=mock.Mock(return_value=[]), behind_by=mock.Mock(return_value=0),
                                 stack_ours=mock.Mock(side_effect=AssertionError)), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(len(SL.plan_prs([1, 2], 8)[0]), 2)


if __name__ == "__main__":
    unittest.main()
