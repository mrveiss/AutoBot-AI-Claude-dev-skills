"""#294: after an INFRA_RC abort of lane L the next cycle plans the other lane first, then alternates; with nothing
eligible there the oldest-candidate rule still decides, so no lane starves."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, os, tempfile, time, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_lane_abort", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_lane_abort", loader))
loader.exec_module(SL)

HOSTED_OLDEST = [23500, 23538, 23540]       # 23500 is a fork PR (hosted lane), the others are ours


class LaneAbort(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(SL, "STATE", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def cycle(self, nums, not_ours, held=()):
        """One planning cycle as cmd_build does it: (ok PR numbers, output)."""
        return self.plan(nums, not_ours, held)

    def abort(self, ok):
        with mock.patch.object(SL, "prebuild_prechecks", side_effect=SystemExit(SL.INFRA_RC)), \
                self.assertRaises(SystemExit):
            SL.prechecks_noting_lane_abort(ok, False, True, True)

    def test_hosted_abort_is_followed_by_an_ours_build_then_the_oldest_rule_again(self):
        first, _ = self.cycle(HOSTED_OLDEST, {23500})
        self.assertEqual(first, [23500])                      # oldest candidate sets the hosted lane
        self.abort(first)
        second, out = self.cycle(HOSTED_OLDEST, {23500})
        self.assertEqual(second, [23538, 23540])              # the ours lane builds on the next cycle
        self.assertIn("DEFERRED #23500", out)
        third, _ = self.cycle(HOSTED_OLDEST, {23500})
        self.assertEqual(third, [23500])                      # no abort in between: oldest-candidate rule

    def test_ours_abort_is_followed_by_a_hosted_build(self):
        first, _ = self.cycle([23538, 23500], {23500})
        self.assertEqual(first, [23538])
        self.abort(first)
        self.assertEqual(self.cycle([23538, 23500], {23500})[0], [23500])

    def test_other_lane_without_an_eligible_candidate_falls_back_to_the_aborted_lane(self):
        first, _ = self.cycle(HOSTED_OLDEST, {23500})
        self.abort(first)
        self.assertEqual(self.cycle([23500, 23538], {23500}, held={23538})[0], [23500])

    def test_order_inside_a_lane_is_unchanged(self):
        first, _ = self.cycle([23500, 23540, 23538], {23500})
        self.abort(first)
        self.assertEqual(self.cycle([23500, 23540, 23538], {23500})[0], [23540, 23538])

    def test_plan_preview_shows_the_lane_the_next_build_takes_and_keeps_the_marker(self):
        self.abort(self.cycle(HOSTED_OLDEST, {23500})[0])
        patches = dict(pr_facts=mock.Mock(side_effect=lambda n: {"headRefOid": f"{n:040d}", "isCrossRepository": False}),
                       check_pr=mock.Mock(return_value=[]), behind_by=mock.Mock(return_value=0),
                       stack_ours_why=mock.Mock(side_effect=lambda prs: (prs[0] != 23500, "x", False)),
                       ensure_scratch=mock.Mock(), fetch_heads=mock.Mock(),
                       plan_chain=mock.Mock(side_effect=lambda base, ok: (ok, None)),
                       git=mock.Mock(return_value=(0, "b" * 40)))
        out = io.StringIO()
        with mock.patch.multiple(SL, **patches), contextlib.redirect_stdout(out):
            SL.cmd_plan(HOSTED_OLDEST, 8)
        self.assertIn("lane: ours (hosted aborted on infra last cycle)", out.getvalue())
        self.assertIn("PLAN (complete): #23538 #23540", out.getvalue())
        self.assertTrue(SL.lane_abort_marker().exists())
        self.assertEqual(self.cycle(HOSTED_OLDEST, {23500})[0], [23538, 23540])     # the build agrees
        self.assertFalse(SL.lane_abort_marker().exists())

    def test_a_held_stack_lock_exits_76_before_the_build_and_writes_no_marker(self):
        ap = SL.build_parser()
        with mock.patch.object(SL, "try_lock", return_value=None), \
                mock.patch.object(SL, "cmd_build", side_effect=AssertionError("cmd_build reached")) as build, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
            SL.dispatch(ap, ap.parse_args(["--build", "23538"]))
        self.assertEqual(e.exception.code, SL.INFRA_RC)         # lock held is an infra 76 ...
        build.assert_not_called()                                # ... raised before cmd_build and its wrapper
        self.assertFalse(SL.lane_abort_marker().exists())        # so it never sets a lane preference

    def plan(self, nums, not_ours, held=(), **kw):
        SL.OURS_MEMO.clear()
        patches = dict(pr_facts=mock.Mock(side_effect=lambda n: {"headRefOid": f"{n:040d}", "isCrossRepository": False}),
                       check_pr=mock.Mock(side_effect=lambda n, f: ["held"] if n in held else []),
                       behind_by=mock.Mock(return_value=0),
                       stack_ours_why=mock.Mock(side_effect=lambda prs: (prs[0] not in not_ours, "x", False)))
        out = io.StringIO()
        with mock.patch.multiple(SL, **patches), contextlib.redirect_stdout(out):
            ok, _ = SL.plan_preferring_other_lane(nums, 8, [], (), [], **kw)
        return [n for n, _ in ok], out.getvalue()

    def test_a_dry_run_build_peeks_the_marker_and_its_own_abort_writes_none(self):
        SL.note_lane_abort(False)                                       # hosted aborted
        self.assertEqual(self.plan(HOSTED_OLDEST, {23500}, peek=True)[0], [23538, 23540])
        self.assertTrue(SL.lane_abort_marker().exists())               # the real build still gets it
        SL.lane_abort_marker().unlink()
        with mock.patch.object(SL, "prebuild_prechecks", side_effect=SystemExit(SL.INFRA_RC)), \
                self.assertRaises(SystemExit):
            SL.prechecks_noting_lane_abort([(23500, {})], True, True, True)   # dry=True
        self.assertFalse(SL.lane_abort_marker().exists())

    def test_a_marker_older_than_the_ttl_steers_nothing_and_is_dropped(self):
        SL.note_lane_abort(False)
        old = time.time() - SL.LANE_ABORT_TTL_S - 5
        os.utime(SL.lane_abort_marker(), (old, old))
        self.assertEqual(self.plan(HOSTED_OLDEST, {23500}, preview=True)[0], [23500])   # oldest-candidate rule
        self.assertFalse(SL.lane_abort_marker().exists())

    def test_the_preview_names_the_lane_only_when_the_preferred_plan_succeeds(self):
        SL.note_lane_abort(False)                                       # prefer ours, but ours is held
        ok, out = self.plan([23500, 23538], {23500}, held={23538}, preview=True)
        self.assertEqual(ok, [23500])
        self.assertNotIn("lane:", out)
        ok, out = self.plan(HOSTED_OLDEST, {23500}, preview=True)
        self.assertIn("lane: ours (hosted aborted on infra last cycle)", out)

    def test_the_marker_write_is_atomic_and_leaves_no_temp_file(self):
        with mock.patch.object(SL.os, "replace", wraps=os.replace) as rep:
            SL.note_lane_abort(True)
        rep.assert_called_once()
        self.assertEqual(SL.lane_abort_marker().read_text(encoding="utf-8"), "ours")
        self.assertEqual([p.name for p in SL.lane_abort_marker().parent.iterdir()], [".lane-infra-abort"])

    def test_a_non_infra_refusal_leaves_no_preference(self):
        with mock.patch.object(SL, "prebuild_prechecks", side_effect=SystemExit(1)), self.assertRaises(SystemExit):
            SL.LANE[:] = [False]
            SL.prechecks_noting_lane_abort([], False, True, True)
        self.assertIsNone(SL.take_aborted_lane())


if __name__ == "__main__":
    unittest.main()
