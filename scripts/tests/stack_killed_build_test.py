"""#359: SIGTERM and SIGHUP end a build through its `finally`, so a killed build gives its slot back. A real child
process runs plan_build_pass against the fake ledger, saved to a file after every write; the test signals it once its
slot is reserved and reads what it left. Hermetic: the child imports _sandbox first (stack state in a temp dir, here
under this test's own temp dir through TMPDIR) and reaches no real ledger, GitHub or git."""
import json, os, signal, subprocess, sys, tempfile, time, unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent

DRIVER = r"""
import argparse, importlib.machinery, importlib.util, json, os, sys, time
from pathlib import Path
tests, out = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(tests))
import _sandbox                         # STACK_LAND_STATE -> a temp dir, before stack-land loads


class FileLedger(_sandbox.FakeLedger):
    def apply(self, op):                # saved after every write: the test reads what this process left
        super().apply(op)
        (out / "ledger.tmp").write_text(json.dumps(sorted(self.sets.get("lg:stacks", ()))), encoding="utf-8")
        os.replace(out / "ledger.tmp", out / "ledger.json")


def wait_for(name):
    while not (out / name).exists():
        time.sleep(0.02)


ld = importlib.machinery.SourceFileLoader("sl_killed_build", str(tests.parent / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_killed_build", ld))
ld.exec_module(SL)
ledger = FileLedger()
SL.live_redis = lambda: ledger
SL.inflight_stacks = lambda exclude=(): []
SL.red_pending_stacks = lambda: []
unpublish = SL.unpublish_live


def member(n):                          # a member's targeted pre-check, still running on its host when the signal lands
    (out / f"member-{n}").touch()
    time.sleep(30)
    return "PASS"


def build(*a):                          # the build's long phase, where the signal lands
    (out / "reserved").touch()
    if os.environ.get("PRECHECK"):      # the targeted pre-check: a worker thread per host, the main thread joins them
        SL.run_on_hosts(["host-a", "host-b"], [1, 2])
    time.sleep(120)


def held_unpublish(sid):                # the cleanup, held open until the test has sent its second signal
    (out / "dropping").touch()
    if os.environ.get("HOLD_CLEANUP"):
        wait_for("second-sent")
    unpublish(sid)


SL.cmd_build, SL.unpublish_live, SL.targeted_one = build, held_unpublish, member
SL.plan_build_pass(argparse.Namespace(prs=[50], max=8, plan=False, build=True, on=None, dry_run=False,
                                      rebuild_red=False, precheck=False, no_precheck=True, no_precheck_targeted="t"))
"""


class KilledBuild(unittest.TestCase):
    def start(self, **env):
        """A build process, returned once it holds its slot reservation (the record lists exactly one)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        log = open(self.out / "log", "w", encoding="utf-8")
        self.addCleanup(log.close)
        env = {**os.environ, "TMPDIR": tmp.name, "STACK_LAND_BUILDER": "killed-build-test", **env}
        self.proc = subprocess.Popen([sys.executable, "-c", DRIVER, str(TESTS), str(self.out)], stdout=log,
                                     stderr=subprocess.STDOUT, env=env)
        self.addCleanup(self.reap, self.proc)
        self.wait_for("reserved")
        self.assertEqual(len(self.reservations()), 1, "the build holds one slot reservation")

    @staticmethod
    def reap(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait()

    def wait_for(self, name, limit=60):
        deadline = time.monotonic() + limit
        while not (self.out / name).exists():
            if self.proc.poll() is not None or time.monotonic() > deadline:
                self.fail(f"the build never reached {name!r} (exit {self.proc.poll()}):\n"
                          + (self.out / "log").read_text(encoding="utf-8"))
            time.sleep(0.02)

    def reservations(self):
        return json.loads((self.out / "ledger.json").read_text(encoding="utf-8"))

    def test_a_signal_after_the_slot_is_reserved_gives_the_slot_back(self):
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=sig.name):
                self.start()
                self.proc.send_signal(sig)
                self.assertEqual(self.proc.wait(timeout=60), 128 + sig, "SystemExit(128 + signum), not a plain kill")
                self.assertEqual(self.reservations(), [], "the finally gave the slot back")

    def test_a_build_killed_in_its_precheck_ends_without_waiting_for_the_hosts(self):
        """The pre-check's worker threads (one per host) would keep the process running until each host's members
        finish: the killed build ends once its own cleanup is done."""
        self.start(PRECHECK="1")
        self.wait_for("member-1")
        self.wait_for("member-2")
        sent = time.monotonic()
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.proc.wait(timeout=60), 128 + signal.SIGTERM)
        self.assertLess(time.monotonic() - sent, 15, "ended while the hosts' 30 s member checks still ran")
        self.assertEqual(self.reservations(), [])

    def test_a_second_signal_during_the_cleanup_cannot_cut_it_short(self):
        self.start(HOLD_CLEANUP="1")
        self.proc.send_signal(signal.SIGTERM)
        self.wait_for("dropping")
        self.proc.send_signal(signal.SIGTERM)
        (self.out / "second-sent").touch()
        self.assertEqual(self.proc.wait(timeout=60), 128 + signal.SIGTERM)
        self.assertEqual(self.reservations(), [], "the reservation was removed after the second signal")


if __name__ == "__main__":
    unittest.main()
