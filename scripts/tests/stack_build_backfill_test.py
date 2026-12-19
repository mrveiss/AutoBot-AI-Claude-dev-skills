"""stack-land --build: members dropped AFTER admission (a conflict in the merge pass, a refused sync) are replaced from
the candidates plan_prs did not reach, so the stack is built with --max members whenever enough are eligible; the number
of candidates examined stays bounded. Everything but the control flow is faked."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_bf", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_bf", loader))
loader.exec_module(SL)


class Backfill(unittest.TestCase):
    def build(self, nums, mx, ineligible=(), conflicts=(), deferred=(), targeted=False):
        """Runs cmd_build; returns (member numbers of the built state, numbers whose facts were read, output)."""
        read, built = [], {}
        facts = lambda n: read.append(n) or {"headRefOid": f"{n:040d}"}
        check = lambda n, f: ["mergeable=CONFLICTING"] if n in ineligible else []
        clash = lambda n, files, inflight, head=None: "shares a file" if n in deferred else ""

        def merge(base, prs):
            kept = [(n, h) for n, h in prs if n not in conflicts]
            return [{"pr": n, "head": h, "merge_sha": "m", "tree": "t"} for n, h in kept], kept

        def finish(state, dry):
            built.update(state)
            return 0
        out = io.StringIO()
        patches = dict(pr_facts=mock.Mock(side_effect=facts), check_pr=mock.Mock(side_effect=check),
                       behind_by=mock.Mock(return_value=0), pr_files=mock.Mock(return_value=[]),
                       inflight_overlap=mock.Mock(side_effect=clash), ensure_scratch=mock.Mock(),
                       prebuild_prechecks=mock.Mock(side_effect=lambda ok, *a: ok),
                       git=mock.Mock(return_value=(0, "base", "")), sync_members=mock.Mock(side_effect=list),
                       fetch_heads=mock.Mock(), merge_dropping_conflicts=merge, new_id=mock.Mock(return_value="s9"),
                       stack_ours=mock.Mock(return_value=False), stack_ours_why=mock.Mock(return_value=(False, "", False)), ejections_state=mock.Mock(return_value={}),
                       finish_build=finish, untested_since=mock.Mock(return_value=""))
        with mock.patch.multiple(SL, **patches), contextlib.redirect_stdout(out):
            try:
                SL.cmd_build(nums, mx, not targeted, targeted=targeted, inflight=[("s0", {})] if deferred else ())
            except SystemExit:                       # "nothing merged": no state was built
                built["prs"] = []
        return [s["pr"] for s in built["prs"]], read, out.getvalue()

    def test_members_dropped_after_admission_are_replaced_from_the_unconsidered_candidates(self):
        nums = list(range(1, 16))                    # like build 20261215-1920: 15 candidates, --max 8
        members, _, out = self.build(nums, 8, ineligible={3}, conflicts={1, 8}, deferred={5})
        self.assertEqual(len(members), 8)
        self.assertEqual(members, [2, 4, 6, 7, 9, 10, 11, 12])
        self.assertIn("backfilling 2 candidate(s)", out)

    def test_nothing_dropped_means_no_backfill_and_the_rest_are_not_considered(self):
        members, read, out = self.build(list(range(1, 16)), 8)
        self.assertEqual((members, sorted(read)), (list(range(1, 9)), list(range(1, 9))))
        self.assertIn("not considered", out)
        self.assertNotIn("backfilling", out)

    def test_the_candidates_examined_are_bounded_at_three_times_max(self):
        nums = list(range(1, 21))
        members, read, out = self.build(nums, 2, conflicts=set(nums))         # nothing ever merges
        self.assertEqual(members, [])
        self.assertLessEqual(len(set(read)), 3 * 2)
        self.assertIn("(--max 2: #7, #8,", out)
        self.assertIn("[cost bound 3 x --max]", out)

    def test_backfilled_members_get_the_targeted_precheck_too(self):
        dropped = []

        def drop(ok):                                # the targeted pre-check fails #9 only
            dropped.extend(n for n, _ in ok if n == 9)
            return [(n, h) for n, h in ok if n != 9]
        nums = list(range(1, 16))
        with mock.patch.object(SL, "drop_targeted_failures", side_effect=drop):
            members, _, out = self.build(nums, 8, conflicts={1, 2}, targeted=True)
        self.assertEqual(dropped, [9])               # #9 was backfilled, not admitted first: still pre-checked
        self.assertNotIn(9, members)
        self.assertEqual(len(members), 8)

    def test_a_short_list_builds_what_is_there(self):
        members, _, _ = self.build([1, 2, 3], 8, conflicts={2})
        self.assertEqual(members, [1, 3])


if __name__ == "__main__":
    unittest.main()
