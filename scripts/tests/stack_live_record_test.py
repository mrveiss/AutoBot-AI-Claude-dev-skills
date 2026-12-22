"""#323: two builders (the landing loop, a coordinator's --build) each keep a local STATE dir but record every live
stack in ONE shared ledger record, and admit a build against the union: the slot cap and the PR/file overlap hold
across builders, an unreachable ledger refuses with INFRA_RC, and an ended or stale stack stops counting. Two loaded
stack-land modules with separate state dirs share one fake ledger; the run and PR reads are faked."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import argparse, contextlib, importlib.machinery, importlib.util, io, json, re, tempfile, unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


LG = load("ledger_live_record", "ledger")


class Builder:
    """One stack-land module with its own STATE dir, wired to the shared ledger."""
    def __init__(self, test, name, ledger):
        self.sl = load("stack_land_live_" + name, "stack-land")
        self.sl.STATE = Path(tempfile.mkdtemp(prefix="stack-live-" + name))
        for p in (mock.patch.object(self.sl, "live_redis", return_value=ledger),
                  mock.patch.object(self.sl, "builder_id", return_value=name)):
            p.start()
            test.addCleanup(p.stop)

    def stack(self, sid, prs, age_h=1, run_id="99", **kw):
        st = {"id": sid, "run_id": run_id, "prs": [{"pr": n, "head": f"h{n}"} for n in prs],
              "created": (datetime.now() - timedelta(hours=age_h)).isoformat(), "landed": [], **kw}
        (self.sl.STATE / f"{sid}.json").write_text(json.dumps(st), encoding="utf-8")
        return st

    def build_args(self, prs, build=True, on=None):
        return argparse.Namespace(prs=prs, max=8, plan=not build, build=build, on=on, dry_run=False,
                                  rebuild_red=False, precheck=False, no_precheck=True, no_precheck_targeted="t")


class Base(unittest.TestCase):
    def setUp(self):
        self.ledger = _sandbox.FakeLedger()
        self.a = Builder(self, "builder-a", self.ledger)
        self.b = Builder(self, "builder-b", self.ledger)
        run = mock.patch.object(self.b.sl, "remote_run", return_value=("in_progress", ""))
        run.start()
        self.addCleanup(run.stop)

    def live(self, builder, sid, prs, files=None, **kw):
        st = builder.stack(sid, prs, **kw)
        builder.sl.publish_live(st, {n: set((files or {}).get(n, [])) for n in prs})
        return st

    def plan_build(self, prs=(50,), on=None, build=True):
        """B's plan_build_pass with planning stubbed: (exit code or None, the `beside` list it planned with)."""
        seen = []
        sl = self.b.sl
        stub = lambda nums, mx, *a: seen.append(a[-1] if len(a) == 5 else a[0]) or 0
        with mock.patch.object(sl, "cmd_build", side_effect=lambda *a: seen.append(a[-1]) or 0), \
                mock.patch.object(sl, "red_pending_stacks", return_value=[]), \
                mock.patch.object(sl, "member_files", side_effect=lambda st: {x["pr"]: set() for x in st["prs"]}), \
                mock.patch.object(sl, "inflight_stacks", side_effect=lambda ex=(): [
                    s for f in sorted(sl.STATE.glob("*.json")) for s in [json.loads(f.read_text())]
                    if s.get("run_id") and not s.get("retired")]), \
                contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            try:
                sl.plan_build_pass(self.b.build_args(list(prs), build, on))
            except SystemExit as e:
                return e.code, err.getvalue(), seen
        return None, err.getvalue(), seen


class Union(Base):
    def test_a_full_cap_across_two_builders_refuses_the_second_build(self):
        self.live(self.a, "20261222-1808", [1])
        self.live(self.a, "20261222-1832", [2])
        rc, err, seen = self.plan_build()
        self.assertEqual(rc, self.b.sl.INFRA_RC)
        self.assertIn("20261222-1808@builder-a", err)
        self.assertEqual(seen, [], "nothing was planned or dispatched")

    def test_one_foreign_stack_leaves_a_slot_and_its_members_are_beside_the_plan(self):
        self.live(self.a, "20261222-1808", [1], {1: ["x.py"]})
        rc, _, seen = self.plan_build()
        self.assertIsNone(rc)
        self.assertEqual(seen, [[("20261222-1808@builder-a", {1: {"x.py"}})]])

    def test_the_union_counts_this_builders_own_stack_too(self):
        self.live(self.a, "20261222-1808", [1])
        self.b.stack("20261222-1837", [2])
        rc, err, _ = self.plan_build()
        self.assertEqual(rc, self.b.sl.INFRA_RC)
        self.assertIn("2 stack(s) already in flight", err)

    def test_a_pr_in_the_other_builders_live_stack_is_deferred(self):
        self.live(self.a, "20261222-1808", [23579])
        _, _, seen = self.plan_build()
        sl, out = self.b.sl, io.StringIO()
        with mock.patch.object(sl, "pr_facts", side_effect=lambda n: {"headRefOid": f"{n:040d}"}), \
                mock.patch.object(sl, "check_pr", return_value=[]), mock.patch.object(sl, "behind_by", return_value=0), \
                mock.patch.object(sl, "pr_files", return_value=["y.py"]), contextlib.redirect_stdout(out):
            ok, _ = sl.plan_prs([23579, 7], 8, [], seen[0])
        self.assertEqual([n for n, _ in ok], [7])
        self.assertRegex(out.getvalue(), r"DEFERRED #23579: is a member of in-flight stack 20261222-1808@builder-a")

    def test_a_file_shared_with_the_other_builders_member_is_deferred(self):
        self.live(self.a, "s1", [1], {1: ["shared.py"]})
        _, _, seen = self.plan_build()
        self.assertIn("shares shared.py with #1", self.b.sl.inflight_overlap(9, ["shared.py"], seen[0]))

    def test_landing_sees_a_member_riding_in_the_other_builders_stack(self):
        self.live(self.a, "s1", [5])
        mine = self.b.stack("s2", [5, 6])
        with mock.patch.object(self.b.sl, "inflight_stacks", return_value=[]):
            self.assertEqual(self.b.sl.inflight_clash(mine, [5, 6]), {5: "s1@builder-a"})


class Dispatch(Base):
    def test_a_dispatched_build_is_recorded_with_its_run_id_files_and_builder(self):
        st = self.a.stack("s1", [1, 2])
        with mock.patch.object(self.a.sl, "member_files", return_value={1: {"a.py"}, 2: set()}):
            self.a.sl.publish_live(st)
        rec = json.loads(self.ledger.h["lg:stack:s1"]["data"])
        self.assertEqual((rec["builder"], rec["run_id"], rec["prs"], rec["files"]),
                         ("builder-a", "99", {"1": "h1", "2": "h2"}, {"1": ["a.py"], "2": []}))

    def test_finish_build_records_the_stack_after_the_run_is_dispatched(self):
        sl = self.a.sl
        st = self.a.stack("s1", [1], run_id=None)
        st["prs"][0].update(merge_sha="m", tree="t")
        st.update(base="b", ours=False, tip="t", branch="stack/s1")
        with mock.patch.object(sl, "git"), mock.patch.object(sl, "dispatch_metadata", return_value=[]), \
                mock.patch.object(sl, "dispatch_stack", return_value=77), mock.patch.object(sl, "save"), \
                mock.patch.object(sl, "supersede_older", return_value=[]), mock.patch.object(sl, "vet_new_stack"), \
                mock.patch.object(sl, "gate_precheck", return_value=True), \
                mock.patch.object(sl, "member_files", return_value={1: set()}), \
                contextlib.redirect_stdout(io.StringIO()):
            sl.finish_build(st, False)
        self.assertEqual(json.loads(self.ledger.h["lg:stack:s1"]["data"])["run_id"], 77)


class Unreachable(Base):
    def test_an_unreachable_ledger_refuses_with_76_never_a_blind_build(self):
        import redis
        self.ledger.down = redis.exceptions.ConnectionError("socket gone")
        rc, err, seen = self.plan_build()
        self.assertEqual(rc, 76)
        self.assertIn("ledger unavailable", err)
        self.assertEqual(seen, [])


class Ending(Base):
    def test_retire_removes_the_record(self):
        st = self.live(self.a, "s1", [1])
        st["retired"] = {"done": True}
        with mock.patch.object(self.a.sl, "retire_branches", return_value=[]), \
                mock.patch.object(self.a.sl, "end_stack", return_value=[]):
            self.a.sl.retire_stack(st, {}, "why")
        self.assertEqual(self.ledger.h, {})

    def test_a_full_land_and_a_partial_land_remove_the_record(self):
        for sid, mark in (("s1", {"landed": [1]}), ("s2", {"partial_landed": {"culprits": [2]}})):
            st = {**self.live(self.a, sid, [1]), **mark}
            self.a.sl.release_live_if_ended(st)
        self.assertEqual(self.ledger.h, {})

    def test_a_live_stack_keeps_its_record(self):
        st = self.live(self.a, "s1", [1])
        self.a.sl.release_live_if_ended(st)
        self.assertEqual(list(self.ledger.h), ["lg:stack:s1"])

    def test_a_drained_stack_is_retired_and_leaves_the_record(self):
        st = self.live(self.a, "s1", [1])
        sl = self.a.sl
        sl.DRAINED[:] = ["s1"]
        sl._LOCK_HELD.append(1)
        self.addCleanup(sl._LOCK_HELD.clear)

        def retire(cur, tips, why):
            cur["retired"] = {"done": True}
            return sl.release_live_if_ended(cur) or []
        with mock.patch.object(sl, "load", return_value=st), mock.patch.object(sl, "left_to_land", return_value=[]), \
                mock.patch.object(sl, "stack_tips", return_value={}), mock.patch.object(sl, "retire_stack", side_effect=retire):
            sl.retire_drained()
        self.assertEqual(self.ledger.h, {})

    def test_a_record_whose_local_state_is_no_longer_in_flight_is_pruned_by_the_next_build(self):
        st = self.live(self.a, "s1", [1], run_id="99")
        st["retired"] = {"done": True}
        (self.a.sl.STATE / "s1.json").write_text(json.dumps(st), encoding="utf-8")
        with mock.patch.object(self.a.sl, "remote_run", return_value=("in_progress", "")):
            rc, _, _ = (lambda r: r)(self.plan_with(self.a))
        self.assertIsNone(rc)
        self.assertEqual(self.ledger.h, {})

    def plan_with(self, builder):
        self.b = builder
        return self.plan_build()


class Stale(Base):
    def remote(self, age_h, run, **kw):
        rec = {"id": "s1", "builder": "builder-a", "prs": {"1": "h1"}, "files": {}, "run_id": "99",
               "created": (datetime.now() - timedelta(hours=age_h)).isoformat(), **kw}
        with mock.patch.object(self.b.sl, "remote_run", return_value=run), \
                mock.patch.object(self.b.sl, "pr_merged", return_value=False), contextlib.redirect_stderr(io.StringIO()):
            return self.b.sl.remote_live(rec)

    def test_an_unconcluded_run_counts_at_any_age(self):
        self.assertTrue(self.remote(500, ("in_progress", "")))

    def test_a_red_run_never_counts(self):
        self.assertFalse(self.remote(1, ("completed", "failure")))

    def test_a_green_stack_with_an_unmerged_member_counts(self):
        self.assertTrue(self.remote(100, ("completed", "success")))

    def test_an_unreadable_run_counts_until_the_age_cap_then_stops(self):
        cap = min(self.b.sl.UNREADABLE_RUN_HOURS, self.b.sl.INFLIGHT_MAX_AGE_HOURS)
        self.assertTrue(self.remote(cap - 1, None))
        self.assertFalse(self.remote(cap + 1, None))

    def test_a_record_with_no_created_stamp_counts_as_aged(self):
        self.assertFalse(self.remote(1, None, created=None))


class Hygiene(unittest.TestCase):
    def test_the_new_code_adds_no_host_address_or_path_literals(self):
        src = (SCRIPTS / "stack-land").read_text(encoding="utf-8")
        block = src[src.index("the shared record of live stacks (#323"):src.index("def sync_live")]
        ledger = (SCRIPTS / "ledger").read_text(encoding="utf-8")
        block += ledger[ledger.index("# ---- live stacks"):ledger.index("# ---- events")]
        self.assertIsNone(re.search(r"\d+\.\d+\.\d+\.\d+|/home/|/etc/|/opt/|~/|\.local\b|\.ts\.net|localhost", block))

    def test_the_builder_identity_comes_from_the_environment_then_the_session_then_the_default(self):
        sl = load("stack_land_live_id", "stack-land")
        with mock.patch.dict("os.environ", {"STACK_LAND_BUILDER": "named"}):
            self.assertEqual(sl.builder_id(), "named")
        with mock.patch.dict("os.environ", {"STACK_LAND_BUILDER": "", "CLAUDE_CODE_SESSION_ID": ""}):
            self.assertEqual(sl.builder_id(), "landing-loop")

    def test_the_ledger_cli_sets_lists_and_deletes_a_record(self):
        r, out = _sandbox.FakeLedger(), io.StringIO()
        rec = json.dumps({"id": "s1", "prs": {"1": "h"}, "builder": "b"})
        with contextlib.redirect_stdout(out):
            LG.cmd_stack(r, argparse.Namespace(action="set", id="s1", json=rec))
            LG.cmd_stacks(r, argparse.Namespace(json=True))
            LG.cmd_stack(r, argparse.Namespace(action="del", id="s1", json=None))
        self.assertIn('"id": "s1"', out.getvalue())
        self.assertEqual(r.h, {})
        with self.assertRaises(SystemExit):
            LG.cmd_stack(r, argparse.Namespace(action="set", id="s1", json='{"id": "other", "prs": {}}'))


if __name__ == "__main__":
    unittest.main()
