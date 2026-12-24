"""stack-land lanes: a stack is built from ours PRs only or not-ours PRs only, so an ours stack always routes to
self-hosted runners. The first eligible candidate sets the lane; the other lane is DEFERRED, never dropped. A PR
whose pure-sync recompute fails on the scratch repo itself sets no lane and waits for the next build (#359)."""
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


OWNER = SL.REPO.split("/")[0]
SYNC, OTHER, MAIN_P = "5" * 40, "6" * 40, "7" * 40     # PR 5's bot sync merge and its two parents
COMMITS = {5: [("a" * 40, OWNER, "0" * 40), (SYNC, SL.BOT, f"{OTHER},{MAIN_P}")], 6: [("b" * 40, OWNER, "1" * 40)]}


def gh_api(path, *extra):
    """PRs 5 and 6, opened by the owner: 5 carries a github-actions[bot] main-sync merge, 6 only owner commits."""
    rows = COMMITS[int(path.split("/pulls/")[1].split("/")[0])]
    answers = {".user.login": OWNER, ".commits": str(len(rows)), ".[].author.login": "\n".join(r[1] for r in rows)}
    return 0, answers.get(extra[-1], "\n".join(f"{sha}\t{who}\t{who}\t{ps}" for sha, who, ps in rows)), ""


def scratch_git(*a, **kw):
    """The scratch repo: MAIN_P is on origin/main; checking out OTHER fails (an object a reset cannot bring back)."""
    if a[:2] == ("merge-base", "--is-ancestor"):
        return (0 if a[2] == MAIN_P else 1), "", ""
    if a[0] == "checkout" and OTHER in a:
        return 1, "", f"fatal: reference is not a tree: {OTHER}"
    return 0, "", ""


class ScratchFailure(unittest.TestCase):
    """#359: the pure-sync recompute failing on the scratch repo's own git operation is no verdict on the PR. It
    waits for the next build: it never sets the lane, is never memoised and never counts as ours."""
    def setUp(self):
        SL.LANE.clear()
        SL.OURS_MEMO.clear()
        facts = lambda n: {"headRefOid": f"{n:040d}", "isCrossRepository": False}
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.multiple(
            SL, pr_facts=mock.Mock(side_effect=facts), check_pr=mock.Mock(return_value=[]),
            behind_by=mock.Mock(return_value=0), gh_api=gh_api, git=scratch_git, reset_scratch=mock.Mock()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def test_a_checkout_failure_defers_the_pr_and_the_next_owner_pr_sets_a_self_hosted_lane(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            ok, _ = SL.plan_prs([5, 6], 8, lanes=True)
        self.assertEqual([n for n, _ in ok], [6])
        self.assertEqual(SL.LANE, [True], "the owner PR set the lane: an ours stack routes self-hosted")
        self.assertIn("DEFERRED #5: ours lookup failed (#5: commit 555555555", out.getvalue())
        self.assertIn("cannot check out parent 666666666", out.getvalue())
        self.assertNotIn((5, f"{5:040d}"), SL.OURS_MEMO)

    def test_a_scratch_failure_never_counts_as_ours(self):
        ours, why, transient = SL.stack_ours_why([5])
        self.assertEqual((ours, transient), (False, True))
        self.assertIn("cannot check out parent", why)


if __name__ == "__main__":
    unittest.main()
