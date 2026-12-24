"""#359: SIGTERM and SIGHUP end a build through its `finally`, so a killed build gives its slot back and exits 76
(INFRA_RC: nothing was decided about the stack). A real child process runs `stack-land --build` (main()) against the
fake ledger, saved to a file after every write; the test signals it once its slot is reserved, inside the step a
scenario picks, and reads what it left. Fake `gh` and `git` executables first on its PATH are that step's child.
Hermetic: the child imports _sandbox first (stack state in a temp dir, here under this test's own temp dir through
TMPDIR) and reaches no real ledger, GitHub or git. In-process tests cover the claim window, the reservation write and
the signal handlers a build puts back."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import argparse, contextlib, importlib.machinery, importlib.util, io, json, os, signal, subprocess, sys, tempfile, time
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
ld = importlib.machinery.SourceFileLoader("sl_killed_inproc", str(TESTS.parent / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_killed_inproc", ld))
ld.exec_module(SL)
INFRA_RC = SL.INFRA_RC

DRIVER = r"""
import importlib.machinery, importlib.util, json, os, sys, time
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
SL.ledger_probe = lambda: None
SL.inflight_stacks = lambda exclude=(): []
SL.red_pending_stacks = lambda: []
unpublish = SL.unpublish_live


def member(n):                          # a member's targeted pre-check, still running on its host when the signal lands
    (out / f"member-{n}").touch()
    time.sleep(30)
    return "PASS"


STEPS = {                               # the step the signal lands in; the fake gh / git first on PATH is its child
    "precheck": lambda: SL.run_on_hosts(["host-a", "host-b"], [1, 2]),
    "gql": lambda: SL.thread_problems(7),                                 # gql retries a failed gh (a SystemExit)
    "history": lambda: SL.own_commits_since(7, "a" * 40, "b" * 40),     # a failed read there kept a culprit record
    "git": lambda: SL.git("checkout", "-q", "--detach", "c" * 40),      # an unbounded scratch git call
    "bounded": lambda: SL.gh_api(f"repos/{SL.REPO}/pulls/7"),           # a bounded call: its child has its own session
}


def run_build(*a):                      # the build's long phase, where the signal lands
    (out / "reserved").touch()
    if os.environ.get("STEP"):
        STEPS[os.environ["STEP"]]()
    time.sleep(120)


def held_unpublish(sid):                # the cleanup, held open until the test has sent its second signal
    (out / "dropping").touch()
    if os.environ.get("HOLD_CLEANUP"):
        wait_for("second-sent")
    unpublish(sid)


def mark_deferred(built=None):          # cmd_build's status posts: what the ledger held when they began
    (out / "deferred.json").write_text((out / "ledger.json").read_text(encoding="utf-8"), encoding="utf-8")


SL.run_build, SL.mark_deferred, SL.unpublish_live, SL.targeted_one = run_build, mark_deferred, held_unpublish, member
SL.scan_own_commits = lambda n, old, new: SL.git("log", "-1", new)
sys.argv = ["stack-land", "--build", "--no-precheck-targeted", "t", "50"]
raise SystemExit(SL.main())
"""

FAKE = r"""#!{python}
import json, os, signal, sys, time
from pathlib import Path
out, name = Path(os.environ["KILLED_OUT"]), Path(sys.argv[0]).name
with open(out / f"{name}-calls", "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")       # one line per call: a graphql query spans lines
if name == "git":
    lock = out / "index.lock"
    lock.touch()                        # as git holds .git/index.lock through a checkout or a merge

    def term(*_):                       # git removes its lock files on SIGTERM; nothing runs on SIGKILL
        lock.unlink()
        os._exit(128 + signal.SIGTERM)
    signal.signal(signal.SIGTERM, term)
(out / f"{name}-started").touch()
time.sleep(30)
"""


class KilledBuild(unittest.TestCase):
    def start(self, preexec_fn=None, **env):
        """A build process, returned once it holds its slot reservation (the record lists exactly one)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        (self.out / "bin").mkdir()
        for name in ("gh", "git"):
            fake = self.out / "bin" / name
            fake.write_text(FAKE.replace("{python}", sys.executable), encoding="utf-8")
            fake.chmod(0o755)
        log = open(self.out / "log", "w", encoding="utf-8")
        self.addCleanup(log.close)
        env = {**os.environ, "TMPDIR": tmp.name, "STACK_LAND_BUILDER": "killed-build-test", "KILLED_OUT": tmp.name,
               "PATH": f"{self.out / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}", **env}
        self.proc = subprocess.Popen([sys.executable, "-c", DRIVER, str(TESTS), str(self.out)], stdout=log,
                                     stderr=subprocess.STDOUT, env=env, preexec_fn=preexec_fn)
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
                self.fail(f"the build never reached {name!r} (exit {self.proc.poll()}):\n" + self.log())
            time.sleep(0.02)

    def ended(self, limit=60):
        """The exit code; a build still running after `limit` seconds fails the test with its log."""
        try:
            return self.proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            self.fail(f"the build did not end within {limit}s of the signal:\n" + self.log())

    def log(self):
        return (self.out / "log").read_text(encoding="utf-8")

    def reservations(self):
        return json.loads((self.out / "ledger.json").read_text(encoding="utf-8"))

    def calls(self, child):
        return (self.out / f"{child}-calls").read_text(encoding="utf-8").splitlines()

    def test_a_signal_after_the_slot_is_reserved_gives_the_slot_back_and_exits_76(self):
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=sig.name):
                self.start()
                self.proc.send_signal(sig)
                self.assertEqual(self.ended(), INFRA_RC, "INFRA_RC: no verdict about the stack, retried")
                self.assertEqual(self.reservations(), [], "the finally gave the slot back")
                self.assertIn(f"--build ended by {sig.name} after its cleanup", self.log())

    def test_the_slot_is_free_before_the_deferral_status_posts_begin(self):
        """A SIGKILL that follows the signal (`timeout -k`, a stop that escalates) can land during those posts."""
        self.start()
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.ended(), INFRA_RC)
        self.assertEqual(json.loads((self.out / "deferred.json").read_text(encoding="utf-8")), [])

    def test_a_step_that_reads_a_failure_and_goes_on_cannot_swallow_the_signal(self):
        """gql retries a failed `gh api graphql`; a failed history read keeps a culprit record and the build goes on.
        Both caught the SystemExit the handler used to raise."""
        for step, child in (("gql", "gh"), ("history", "git")):
            with self.subTest(step=step):
                self.start(STEP=step)
                self.wait_for(f"{child}-started")
                self.proc.send_signal(signal.SIGTERM)
                self.assertEqual(self.ended(20), INFRA_RC)
                self.assertEqual(len(self.calls(child)), 1, "the failed step was not retried")
                self.assertEqual(self.reservations(), [])

    def test_a_scratch_git_child_gets_sigterm_so_it_removes_its_index_lock(self):
        """subprocess.run SIGKILLs the child of an interrupted call: git could not remove .git/index.lock, and every
        later build's checkout would fail on it."""
        self.start(STEP="git")
        self.wait_for("git-started")
        self.proc.send_signal(signal.SIGTERM)        # the build's PID only: git gets no signal of its own
        self.assertEqual(self.ended(20), INFRA_RC)
        self.assertFalse((self.out / "index.lock").exists(), "the git child was killed before it could clean up")

    def test_a_bounded_step_is_stopped_not_waited_for(self):
        """A bounded call's child runs in its own session, so the signal never reaches it, and Popen's exit waited
        for its whole 30 s."""
        self.start(STEP="bounded")
        self.wait_for("gh-started")
        sent = time.monotonic()
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.ended(), INFRA_RC)
        self.assertLess(time.monotonic() - sent, 15)

    def test_a_build_killed_in_its_precheck_ends_without_waiting_for_the_hosts(self):
        """The pre-check's worker threads (one per host) would keep the process running until each host's members
        finish: the killed build ends once its own cleanup is done."""
        self.start(STEP="precheck")
        self.wait_for("member-1")
        self.wait_for("member-2")
        sent = time.monotonic()
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.ended(), INFRA_RC)
        self.assertLess(time.monotonic() - sent, 15, "ended while the hosts' 30 s member checks still ran")
        self.assertEqual(self.reservations(), [])

    def test_a_second_signal_during_the_cleanup_cannot_cut_it_short(self):
        self.start(HOLD_CLEANUP="1")
        self.proc.send_signal(signal.SIGTERM)
        self.wait_for("dropping")
        self.proc.send_signal(signal.SIGTERM)
        (self.out / "second-sent").touch()
        self.assertEqual(self.ended(), INFRA_RC)
        self.assertEqual(self.reservations(), [], "the reservation was removed after the second signal")

    def test_a_sighup_ignored_when_the_build_starts_stays_ignored(self):
        """`nohup` ignores SIGHUP so that closing the terminal does not end the build: the trap keeps it so."""
        self.start(preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
        self.proc.send_signal(signal.SIGHUP)
        time.sleep(1)
        self.assertIsNone(self.proc.poll(), "a hangup ended a build started under nohup")
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.ended(), INFRA_RC)
        self.assertEqual(self.reservations(), [])


ST = {"id": "s1", "prs": [{"pr": 1, "head": "h1"}], "tip": "t", "base": "b", "ours": False, "branch": "stack/s1",
      "created": "now", "run_id": None}


class InProcess(unittest.TestCase):
    """The claim window, the reservation write and the handlers, against the fake ledger; the signal's exception is
    raised where the signal would land."""
    def setUp(self):
        self.ledger = _sandbox.FakeLedger()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.multiple(
            SL, live_redis=lambda: self.ledger, RESERVED=[], member_files=mock.Mock(return_value={1: set()}),
            inflight_stacks=mock.Mock(return_value=[]), red_pending_stacks=mock.Mock(return_value=[])))
        self.retire = stack.enter_context(mock.patch.object(SL, "retire_branches", return_value=[]))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.st = json.loads(json.dumps(ST))

    def records(self):
        return sorted(self.ledger.sets.get("lg:stacks", ()))

    def killed_after(self, fn):
        """fn, then the signal's exception: the ledger applied the write, its reply was never read."""
        def go(*a, **k):
            fn(*a, **k)
            raise SL.BuildKilled(signal.SIGTERM)
        return go

    def plan_build(self, cmd_build):
        a = argparse.Namespace(prs=[50], max=8, plan=False, build=True, on=None, dry_run=False, rebuild_red=False,
                               precheck=False, no_precheck=True, no_precheck_targeted="t")
        with mock.patch.object(SL, "cmd_build", cmd_build):
            return SL.plan_build_pass(a)

    def test_a_build_killed_before_its_run_id_is_recorded_frees_its_claim_and_retires_the_branch(self):
        SL.reserve_slot()
        SL.claim_stack(self.st)
        self.assertEqual(self.records(), ["s1"], "the claim replaced the reservation")
        with mock.patch.object(SL, "dispatch_metadata", return_value=[]), \
                mock.patch.object(SL, "dispatch_stack", side_effect=SL.BuildKilled(signal.SIGTERM)), \
                self.assertRaises(SL.BuildKilled):
            SL.dispatch_claimed(self.st)
        self.assertEqual(self.records(), [], "a claim with no run id held a slot until its TTL")
        self.assertEqual(self.retire.call_args.args[2], SL.UNRECORDED_RETIRE_REASON)

    def test_a_build_killed_while_the_ledger_applies_its_claim_frees_it(self):
        SL.reserve_slot()
        led = SL.ledger_module()
        with mock.patch.object(led, "reserve_stack", side_effect=self.killed_after(led.reserve_stack)), \
                self.assertRaises(SL.BuildKilled):
            SL.claim_stack(self.st)
        SL.drop_reservation()
        self.assertEqual(self.records(), [])
        self.assertEqual(self.retire.call_args.args[2], SL.CLAIM_RETIRE_REASON)

    def test_a_build_killed_while_the_ledger_applies_its_reservation_gives_it_back(self):
        led = SL.ledger_module()
        with mock.patch.object(led, "reserve_stack", side_effect=self.killed_after(led.reserve_stack)), \
                self.assertRaises(SL.BuildKilled):
            self.plan_build(mock.Mock(return_value=0))
        self.assertEqual(self.records(), [])

    def test_a_build_puts_back_the_signal_handlers_it_replaced(self):
        """A test runner (or any in-process caller) gets its own SIGTERM/SIGHUP handling back after the build."""
        before = {s: signal.getsignal(s) for s in SL.EXIT_SIGNALS}
        during = []
        self.assertEqual(self.plan_build(lambda *a: during.append(signal.getsignal(signal.SIGTERM)) or 0), 0)
        self.assertEqual(during, [SL.exit_on_signal])
        self.assertEqual({s: signal.getsignal(s) for s in SL.EXIT_SIGNALS}, before)
        self.assertEqual(self.records(), [])

    def test_the_signal_is_neither_a_system_exit_nor_an_exception(self):
        """Every `except SystemExit` / `except Exception` that reads a failed step and goes on lets it through."""
        self.assertFalse(issubclass(SL.BuildKilled, (SystemExit, Exception)))


if __name__ == "__main__":
    unittest.main()
