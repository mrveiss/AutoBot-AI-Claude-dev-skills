"""#330: a red stack awaiting its partial land is recorded in the shared ledger as `red-pending`: it holds NO CI slot
(the cap ignores it) but its PRs and files still count for overlap, another builder defers its members by name, and
the record goes when the partial land completes, the stack is retired or drained, or it ages out. Two stack-land
modules with separate STATE dirs share one fake ledger (as in stack_live_record_test)."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, io, json, unittest
from datetime import datetime, timedelta
from unittest import mock

from stack_live_record_test import LG, Base


class RedPending(Base):
    def setUp(self):
        super().setUp()
        self.pending, self.files = {}, {}

    def red(self, builder, sid, prs, files=None, age_h=1):
        """A concluded-red stack of `builder` with its partial land pending, plus its pass that publishes it."""
        st = builder.stack(sid, prs, age_h=age_h)
        self.pending.setdefault(builder, []).append(st)
        self.files.update({n: set(fs) for n, fs in (files or {}).items()})
        return st

    def run_pass(self, builder, prs=(50,), build=True, left=None, pending=None, on=None):
        """`builder`'s plan_build_pass with planning stubbed: (exit code, stderr, the `beside` it planned with)."""
        sl, seen = builder.sl, []
        mine = self.pending.get(builder, []) if pending is None else pending
        with mock.patch.object(sl, "cmd_build", side_effect=lambda *a: seen.append(a[-1]) or 0), \
                mock.patch.object(sl, "cmd_plan", side_effect=lambda *a: seen.append(a[-1]) or 0), \
                mock.patch.object(sl, "red_pending_stacks", return_value=mine), \
                mock.patch.object(sl, "left_to_land", side_effect=lambda st: [x["pr"] for x in st["prs"]] if left is None else left), \
                mock.patch.object(sl, "member_files", side_effect=lambda st: {x["pr"]: set(self.files.get(x["pr"], ())) for x in st["prs"]}), \
                mock.patch.object(sl, "inflight_stacks", return_value=[]), \
                contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            try:
                sl.plan_build_pass(builder.build_args(list(prs), build, on))
            except SystemExit as e:
                return e.code, err.getvalue(), seen
        return None, err.getvalue(), seen

    def rec(self, sid):
        return json.loads(self.ledger.h["lg:stack:" + sid]["data"])

    # ---- AC1: published as red-pending, no slot, counts for overlap ----
    def test_a_red_pending_stack_is_published_marked_red_pending_with_no_expiry(self):
        self.red(self.a, "r1", [1], {1: ["x.py"]})
        self.assertEqual(self.run_pass(self.a)[0], None)
        rec = self.rec("r1")
        self.assertEqual((rec["state"], rec["prs"], rec["files"]), ("red-pending", {"1": "h1"}, {"1": ["x.py"]}))
        self.assertEqual(self.ledger.ttl, {}, "a red-pending record has no reservation TTL")

    def test_red_pending_records_take_no_slot_in_the_cap(self):
        self.red(self.a, "r1", [1])
        self.red(self.a, "r2", [2])
        self.run_pass(self.a)
        self.assertEqual(self.run_pass(self.b, (50,))[0], None, "two red-pending records leave both slots free")
        self.assertEqual(LG.reserve_stack(self.ledger, {"id": "n1", "prs": {"7": "h"}}, 1, 60), "")
        self.assertIn("1 stack(s) already live (n1)", LG.reserve_stack(self.ledger, {"id": "n2", "prs": {"8": "h"}}, 1, 60))

    def test_a_live_stack_still_takes_a_slot_beside_a_red_pending_one(self):
        self.red(self.a, "r1", [1])
        self.run_pass(self.a)
        self.live(self.a, "l1", [2])
        self.live(self.a, "l2", [3])
        self.assertEqual(self.run_pass(self.b)[0], self.b.sl.INFRA_RC)

    def test_a_red_pending_record_counts_for_pr_overlap_in_the_atomic_reserve(self):
        self.red(self.a, "r1", [1])
        self.run_pass(self.a)
        why = LG.reserve_stack(self.ledger, {"id": "n1", "prs": {"1": "h"}}, 5, 60)
        self.assertEqual(why, "#1 is a member of red-pending stack r1")
        self.assertNotIn("lg:stack:n1", self.ledger.h)

    # ---- AC2: another builder never admits a member, and names it DEFERRED ----
    def test_another_builder_defers_a_red_pending_member_naming_the_stack(self):
        self.red(self.a, "r1", [23579], {23579: ["x.py"]})
        self.run_pass(self.a)
        _, _, seen = self.run_pass(self.b, pending=[])
        sl, out = self.b.sl, io.StringIO()
        with mock.patch.object(sl, "pr_facts", side_effect=lambda n: {"headRefOid": f"{n:040d}"}), \
                mock.patch.object(sl, "check_pr", return_value=[]), mock.patch.object(sl, "behind_by", return_value=0), \
                mock.patch.object(sl, "pr_files", return_value=["y.py"]), contextlib.redirect_stdout(out):
            ok, _ = sl.plan_prs([23579, 7], 8, [], seen[0])
        self.assertEqual([n for n, _ in ok], [7])
        self.assertRegex(out.getvalue(), r"DEFERRED #23579: member of red stack r1@builder-a: partial land pending")

    def test_another_builder_defers_a_pr_sharing_a_file_with_a_red_pending_member(self):
        self.red(self.a, "r1", [1], {1: ["shared.py"]})
        self.run_pass(self.a)
        _, _, seen = self.run_pass(self.b, pending=[])
        self.assertIn("shares shared.py with #1 of red stack r1@builder-a: partial land pending",
                      self.b.sl.inflight_overlap(9, ["shared.py"], seen[0]))

    def test_a_partial_land_does_not_merge_a_member_riding_in_another_builders_red_pending_stack(self):
        self.red(self.a, "r1", [5])
        self.run_pass(self.a)
        mine = self.b.stack("s2", [5, 6])
        with mock.patch.object(self.b.sl, "inflight_stacks", return_value=[]):
            self.assertEqual(self.b.sl.inflight_clash(mine, [5, 6]), {5: "r1@builder-a"})

    # ---- AC3: removed when the partial land completes, retire, drain, or ages out ----
    def test_the_record_goes_when_the_partial_land_records_its_verdict(self):
        st = self.red(self.a, "r1", [1])
        self.run_pass(self.a)
        self.assertIn("lg:stack:r1", self.ledger.h)
        st["partial_verdict"] = {"verdict": "ejected"}
        (self.a.sl.STATE / "r1.json").write_text(json.dumps(st), encoding="utf-8")
        self.run_pass(self.a, pending=[])          # no longer pending: the next pass drops its record
        self.assertEqual(self.ledger.h, {})

    def test_the_record_goes_when_the_partial_land_completes_or_the_stack_is_retired(self):
        for sid, mark in (("s1", {"partial_landed": {"culprits": [2]}}), ("s2", {"retired": {"done": True}})):
            st = {**self.red(self.a, sid, [1]), **mark}
            self.a.sl.publish_live(st, {1: set()}, "red-pending")
            self.a.sl.release_live_if_ended(st)
        self.assertEqual(self.ledger.h, {})

    def test_a_drained_red_pending_stack_loses_its_record(self):
        self.red(self.a, "r1", [1])
        self.run_pass(self.a)
        self.assertIn("lg:stack:r1", self.ledger.h)
        self.run_pass(self.a, left=[])             # every member merged elsewhere
        self.assertEqual(self.ledger.h, {})

    def test_a_red_stack_that_was_published_live_moves_to_red_pending_not_removed(self):
        st = self.live(self.a, "r1", [1])
        self.assertEqual(self.rec("r1")["state"], "live")
        self.pending = {self.a: [st]}
        self.run_pass(self.a)
        self.assertEqual(self.rec("r1")["state"], "red-pending")

    def test_another_builders_red_pending_record_ages_out_but_not_through_the_reservation_ttl(self):
        self.red(self.a, "r1", [1], age_h=1)
        self.run_pass(self.a)
        self.ledger.expire_claims()
        self.assertIn("lg:stack:r1", self.ledger.h)
        recs = LG.live_stacks(self.ledger)
        cap = self.b.sl.INFLIGHT_MAX_AGE_HOURS
        self.assertEqual(self.b.sl.pending_records(recs, set())[1], [])
        old = [{**recs[0], "created": (datetime.now() - timedelta(hours=cap + 1)).isoformat()}]
        self.assertEqual(self.b.sl.pending_records(old, set())[1], ["r1"])
        self.assertEqual(self.b.sl.pending_records([{**recs[0], "created": None}], set())[1], ["r1"])

    def test_another_builder_never_removes_a_red_pending_record_it_does_not_own(self):
        self.red(self.a, "r1", [1])
        self.run_pass(self.a)
        self.run_pass(self.b, pending=[])
        self.assertIn("lg:stack:r1", self.ledger.h)

    # ---- a remote `live` record whose run went red is never deleted by a non-owner ----
    def red_run(self, age_h=1, run=("completed", "failure")):
        """A's published live record, its run red, A never republishing; B's pass reads that run."""
        self.live(self.a, "r1", [23579], {23579: ["x.py"]}, age_h=age_h)
        patch = mock.patch.object(self.b.sl, "remote_run", return_value=run)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_remote_live_record_whose_run_went_red_stays_and_its_members_stay_deferred(self):
        self.red_run()
        before = self.ledger.h["lg:stack:r1"]["data"]
        rc, _, seen = self.run_pass(self.b, pending=[])
        self.assertIsNone(rc)
        self.assertIn("lg:stack:r1", self.ledger.h, "B must not delete A's live record because its run went red")
        self.assertEqual(self.ledger.h["lg:stack:r1"]["data"], before, "B left A's record alone")
        self.assertEqual([sid for sid, _ in seen[0]], ["r1@builder-a"])
        sl, out = self.b.sl, io.StringIO()
        with mock.patch.object(sl, "pr_facts", side_effect=lambda n: {"headRefOid": f"{n:040d}"}), \
                mock.patch.object(sl, "check_pr", return_value=[]), mock.patch.object(sl, "behind_by", return_value=0), \
                mock.patch.object(sl, "pr_files", return_value=["y.py"]), contextlib.redirect_stdout(out):
            ok, _ = sl.plan_prs([23579, 7], 8, [], seen[0])
        self.assertEqual([n for n, _ in ok], [7])
        self.assertRegex(out.getvalue(), r"DEFERRED #23579: member of red stack r1@builder-a: partial land pending")

    def test_a_remote_red_run_holds_no_slot(self):
        self.red_run()
        self.live(self.a, "l1", [2])
        runs = lambda rec: ("completed", "failure") if rec["id"] == "r1" else ("in_progress", "")
        with mock.patch.object(self.b.sl, "remote_run", side_effect=runs):
            self.assertIsNone(self.run_pass(self.b, pending=[])[0], "one live + one red leaves a slot free")

    def test_a_remote_record_is_removed_by_a_non_owner_only_when_aged_or_green_and_fully_landed(self):
        self.red_run(age_h=self.b.sl.INFLIGHT_MAX_AGE_HOURS + 1)
        self.run_pass(self.b, pending=[])
        self.assertEqual(self.ledger.h, {}, "a red record past the age cap is pruned")
        self.live(self.a, "g1", [4])
        with mock.patch.object(self.b.sl, "remote_run", return_value=("completed", "success")), \
                mock.patch.object(self.b.sl, "pr_merged", return_value=True):
            self.run_pass(self.b, pending=[])
        self.assertEqual(self.ledger.h, {}, "a green record with every member merged is pruned")

    # ---- #336: no ledger write under --dry-run ----
    def test_dry_run_writes_and_removes_nothing(self):
        self.red(self.a, "r1", [1])
        self.run_pass(self.a)
        before = json.dumps(self.ledger.h, sort_keys=True)
        sl = self.a.sl
        self.addCleanup(sl.dry().DRY.__setitem__, 0, False)
        sl.dry().DRY[0] = True
        self.red(self.a, "r2", [2])
        with contextlib.redirect_stdout(io.StringIO()):
            self.run_pass(self.a, pending=[self.pending[self.a][1]])   # r2 would be published, r1 would be dropped
        self.assertEqual(json.dumps(self.ledger.h, sort_keys=True), before)


if __name__ == "__main__":
    unittest.main()
