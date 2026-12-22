"""#333: residuals of the shared live-stack record. (1) a build longer than the claim TTL keeps its reservation (fake
clock); (2) a write_live failure after dispatch keeps the claim, supersedes older stacks and is written on the retry;
(3) ghost index ids are reaped on read; (4) an existing id's members cannot be changed. --dry-run writes nothing."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, json, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


LG = load("ledger_live_residuals", "ledger")
SL = load("stack_land_live_residuals", "stack-land")


@contextlib.contextmanager
def dry_run():
    flag = SL.dry().DRY
    old, flag[0] = flag[0], True
    try:
        yield
    finally:
        flag[0] = old


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class TimedLedger(_sandbox.FakeLedger):
    """FakeLedger whose TTLs follow a fake clock: a hash whose deadline passed is gone on the next read."""
    def __init__(self, clock):
        super().__init__()
        self.clock, self.deadline = clock, {}

    def _purge(self):
        for k in [k for k, d in self.deadline.items() if d <= self.clock.t]:
            self.h.pop(k, None)
            self.deadline.pop(k)
            self.ttl.pop(k, None)

    def apply(self, op):
        super().apply(op)
        if op[0] == "expire":
            self.deadline[op[1]] = self.clock.t + op[2]
        elif op[0] in ("persist", "delete"):
            self.deadline.pop(op[1], None)

    def hget(self, k, f):
        self._purge()
        return super().hget(k, f)


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.ledger = TimedLedger(self.clock)
        SL.STATE = Path(tempfile.mkdtemp(prefix="stack-live-residuals-"))
        for p in (mock.patch.object(SL, "live_redis", return_value=self.ledger),
                  mock.patch.object(SL, "builder_id", return_value="b"),
                  mock.patch.object(SL, "CLAIM_CLOCK", self.clock),
                  mock.patch.object(SL, "RESERVED", []), mock.patch.object(SL, "LAST_REFRESH", [0.0])):
            p.start()
            self.addCleanup(p.stop)

    def has(self, sid):
        return self.ledger.hget("lg:stack:" + sid, "data") is not None


class TtlRefresh(Base):
    def test_a_build_longer_than_the_ttl_keeps_its_reservation(self):
        SL.reserve_slot()
        rid = SL.RESERVED[0]
        for _ in range(8):                      # 8 * 1200s = 9600s of build, far past the 3600s TTL
            self.clock.t += SL.CLAIM_REFRESH_S
            SL.refresh_reservation()
        self.assertTrue(self.has(rid), "the reservation expired during a long build")

    def test_a_stuck_build_that_stops_refreshing_still_expires(self):
        SL.reserve_slot()
        self.clock.t += SL.CLAIM_TTL_S + 1
        self.assertFalse(self.has(SL.RESERVED[0]))

    def test_a_refresh_is_rate_limited_by_the_clock(self):
        SL.reserve_slot()
        before = dict(self.ledger.deadline)
        self.clock.t += 1
        SL.refresh_reservation()
        self.assertEqual(self.ledger.deadline, before, "refreshed again before CLAIM_REFRESH_S passed")

    def test_a_step_longer_than_the_ttl_gets_its_own_budget(self):
        SL.reserve_slot()
        SL.refresh_reservation(SL.CLAIM_TTL_S * 3)
        self.clock.t += SL.CLAIM_TTL_S * 2
        self.assertTrue(self.has(SL.RESERVED[0]))

    def test_the_precheck_steps_refresh_the_reservation(self):
        SL.reserve_slot()
        st = {"precheck": True, "short_check": True, "branch": "b"}
        seen = []
        def step(*a, **k):
            self.clock.t += 3000
            seen.append(self.has(SL.RESERVED[0]))
            return True
        with mock.patch.object(SL, "run_precheck", side_effect=step), mock.patch.object(SL, "run_guards", side_effect=step):
            self.assertTrue(SL.gate_precheck(st))
        self.assertEqual(seen, [True, True, True])

    def test_dry_run_refreshes_nothing(self):
        SL.reserve_slot()
        rid = SL.RESERVED[0]
        self.clock.t += SL.CLAIM_REFRESH_S
        before = json.dumps({"d": self.ledger.deadline, "h": self.ledger.h}, sort_keys=True)
        with dry_run():
            SL.refresh_reservation()
        self.assertEqual(json.dumps({"d": self.ledger.deadline, "h": self.ledger.h}, sort_keys=True), before)


class RunIdRetry(Base):
    def finish(self, fail):
        st = {"id": "s1", "run_id": None, "landed": [], "prs": [{"pr": 1, "head": "h1", "merge_sha": "m", "tree": "t"}],
              "base": "b", "ours": False, "tip": "t", "branch": "stack/s1", "created": "now"}
        def dispatch(*a, **k):
            if fail:
                self.ledger.down = ConnectionError("down after dispatch")
            return "77"
        with mock.patch.object(SL, "git"), mock.patch.object(SL, "dispatch_metadata", return_value=[]), \
                mock.patch.object(SL, "dispatch_stack", side_effect=dispatch), mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "supersede_older", return_value=[]) as sup, mock.patch.object(SL, "vet_new_stack"), \
                mock.patch.object(SL, "gate_precheck", return_value=True), \
                mock.patch.object(SL, "ledger_errors", return_value=(ConnectionError,)), \
                mock.patch.object(SL, "member_files", return_value={1: {"a.py"}}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                rc = SL.finish_build(st, False)
            except SystemExit as e:
                self.fail(f"finish_build exited {e.code} after dispatch: {err.getvalue()}")
        return st, rc, sup, err.getvalue()

    def test_a_write_failure_after_dispatch_keeps_the_claim_and_supersedes_older_stacks(self):
        st, rc, sup, err = self.finish(fail=True)
        self.assertEqual(rc, 0)
        sup.assert_called_once()
        self.assertIn("retried on the next pass", err)
        self.ledger.down = None
        self.assertTrue(self.has("s1"), "the claim was lost")
        self.assertIsNone(json.loads(self.ledger.h["lg:stack:s1"]["data"])["run_id"])

    def test_the_next_pass_writes_the_run_id(self):
        st, *_ = self.finish(fail=True)
        self.ledger.down = None
        self.clock.t += SL.CLAIM_TTL_S - 1
        with mock.patch.object(SL, "member_files", return_value={1: {"a.py"}}):
            SL.sync_live([st | {"run_id": "77"}], [], [])
        self.assertEqual(json.loads(self.ledger.h["lg:stack:s1"]["data"])["run_id"], "77")
        self.assertNotIn("lg:stack:s1", self.ledger.deadline, "a recorded run has no TTL")

    def test_a_dry_run_retry_writes_nothing(self):
        before = json.dumps(self.ledger.h, sort_keys=True)
        with dry_run(), contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(SL.write_live({"id": "s9", "prs": {"1": "h"}, "run_id": "5"}, strict=False))
        self.assertEqual(json.dumps(self.ledger.h, sort_keys=True), before)


class IndexAndMembers(Base):
    def rec(self, sid, prs, run_id=None):
        return {"id": sid, "builder": "b", "prs": {str(n): "h" for n in prs}, "files": {}, "run_id": run_id}

    def put(self, rec, ttl=3600):
        with self.ledger.pipeline() as p:
            LG._write_stack(p, rec, ttl)
            p.execute()

    def test_ghost_ids_are_reaped_on_read(self):
        self.put(self.rec("live", [1]))
        self.put(self.rec("ghost", [2]))
        self.ledger.h.pop("lg:stack:ghost")
        self.assertEqual([x["id"] for x in LG.live_stacks(self.ledger)], ["live"])
        self.assertEqual(self.ledger.smembers(LG.STACK_INDEX), {"live"})

    def test_a_dry_run_read_reaps_nothing(self):
        self.put(self.rec("ghost", [2]))
        self.ledger.h.pop("lg:stack:ghost")
        with dry_run():
            SL.live_records()
        self.assertEqual(self.ledger.smembers(LG.STACK_INDEX), {"ghost"})
        SL.live_records()
        self.assertEqual(self.ledger.smembers(LG.STACK_INDEX), set())

    def test_an_unparseable_but_present_record_is_not_reaped(self):
        self.put(self.rec("odd", [3]))
        self.ledger.h["lg:stack:odd"]["data"] = "{not json"
        LG.live_stacks(self.ledger)
        self.assertIn("odd", self.ledger.smembers(LG.STACK_INDEX))

    def test_set_refuses_to_change_an_existing_ids_members(self):
        self.put(self.rec("s1", [1]))
        why = LG.set_stack(self.ledger, self.rec("s1", [1, 2]), 3600)
        self.assertIn("different members", why)
        self.assertEqual(set(json.loads(self.ledger.h["lg:stack:s1"]["data"])["prs"]), {"1"})

    def test_set_with_the_same_members_updates_the_record(self):
        self.put(self.rec("s1", [1]))
        self.assertEqual(LG.set_stack(self.ledger, self.rec("s1", [1], "9"), 3600), "")
        self.assertEqual(json.loads(self.ledger.h["lg:stack:s1"]["data"])["run_id"], "9")

    def test_a_racing_change_of_the_members_is_detected_by_the_hash_watch(self):
        self.put(self.rec("s1", [1]))
        racer = self.rec("s1", [2])
        self.ledger.before_execute.append(lambda: self.ledger.apply(("hset", "lg:stack:s1", {"data": json.dumps(racer)})))
        why = LG.set_stack(self.ledger, self.rec("s1", [1], "9"), 3600)
        self.assertIn("different members", why)
        self.assertEqual(set(json.loads(self.ledger.h["lg:stack:s1"]["data"])["prs"]), {"2"})


if __name__ == "__main__":
    unittest.main()
