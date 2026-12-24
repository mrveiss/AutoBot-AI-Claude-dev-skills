"""#359: SIGTERM and SIGHUP end a build through its `finally`, so a killed build gives its slot back and exits 76
(INFRA_RC: nothing was decided about the stack). A real child process runs `stack-land --build` (main()) against the
fake ledger, saved to a file after every write; the test signals it once its slot is reserved, inside the step a
scenario picks, and reads what it left. Fake `gh` and `git` executables first on its PATH are that step's child.
Hermetic: the child imports _sandbox first (stack state in a temp dir, here under this test's own temp dir through
TMPDIR) and reaches no real ledger, GitHub or git. In-process tests cover the claim and dispatch windows, main()'s
exit by how far the dispatch got, the reservation write, a regen recipe's group and the signal handlers a build puts
back; their gh and git calls are faked."""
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
import importlib.machinery, importlib.util, json, os, signal, sys, time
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


class Finalized:
    def __del__(self):                  # the signal's handler runs in this finalizer: Python discards what it raises
        signal.raise_signal(signal.SIGTERM)
        for _ in range(1000):
            pass


def finalizer():
    wait_for("go")
    Finalized()                         # dropped at once: its __del__ runs here


def failing_hook(u):                    # the hook the build replaces, still running when the signal lands
    signal.raise_signal(signal.SIGTERM)
    for _ in range(1000):
        pass


class Broken:
    def __del__(self):
        raise ValueError("a finalizer failed")


def hook():
    wait_for("go")
    Broken()                            # its error goes to failing_hook, inside the build's own hook


if os.environ.get("STEP") == "hook":
    sys.unraisablehook = failing_hook


STEPS = {                               # the step the signal lands in; the fake gh / git first on PATH is its child
    "precheck": lambda: SL.run_on_hosts(["host-a", "host-b"], [1, 2]),
    "gql": lambda: SL.thread_problems(7),                                 # gql retries a failed gh (a SystemExit)
    "history": lambda: SL.own_commits_since(7, "a" * 40, "b" * 40),     # a failed read there kept a culprit record
    "git": lambda: SL.git("checkout", "-q", "--detach", "c" * 40),      # an unbounded scratch git call
    "bounded": lambda: SL.gh_api(f"repos/{SL.REPO}/pulls/7"),           # a bounded call: its child has its own session
    "finalizer": finalizer,
    "hook": hook,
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
if os.environ.get("CUT_OUTPUT"):        # what it printed before the kill ends inside a two-byte character
    sys.stdout.buffer.write('{"data": "Labdien, \u0101'.encode()[:-1])
    sys.stdout.flush()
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

    def test_a_kill_that_cuts_a_childs_output_mid_character_still_ends_the_build(self):
        """The output drained after the child is stopped ends inside a multi-byte character. Decoded strictly, it
        raised UnicodeDecodeError in place of the kill: gql retried that as a bad answer (and later signals were
        ignored), and a bounded call ended the build as an uncaught error."""
        for step in ("gql", "bounded"):
            with self.subTest(step=step):
                self.start(STEP=step, CUT_OUTPUT="1")
                self.wait_for("gh-started")
                self.proc.send_signal(signal.SIGTERM)
                self.assertEqual(self.ended(20), INFRA_RC)
                self.assertEqual(len(self.calls("gh")), 1, "the cut answer was retried")
                self.assertIn("--build ended by SIGTERM after its cleanup", self.log())
                self.assertEqual(self.reservations(), [])

    def test_a_kill_whose_handler_ran_in_a_finalizer_still_ends_the_build(self):
        """Python discards an exception raised in a finalizer (a __del__): the kill was lost there, the build went on
        and every later signal was ignored. With no delay the kill is sent again while the main thread is still in the
        hook that caught it: it was raised there, and discarded for good."""
        for delay in ("0.05", "0"):
            with self.subTest(delay=delay):
                self.start(STEP="finalizer", STACK_LAND_REDELIVER_AFTER_S=delay)
                (self.out / "go").touch()
                self.assertEqual(self.ended(20), INFRA_RC)
                self.assertIn("--build ended by SIGTERM after its cleanup", self.log())
                self.assertEqual(self.reservations(), [])

    def test_a_kill_that_lands_inside_the_unraisable_hook_still_ends_the_build(self):
        """What is raised in sys.unraisablehook is discarded too, whatever the hook was called for."""
        self.start(STEP="hook")
        (self.out / "go").touch()
        self.assertEqual(self.ended(20), INFRA_RC)
        self.assertIn("--build ended by SIGTERM after its cleanup", self.log())
        self.assertEqual(self.reservations(), [])


ST = {"id": "s1", "prs": [{"pr": 1, "head": "h1", "merge_sha": "m" * 40, "tree": "e" * 40}], "tip": "t" * 40,
      "base": "b" * 40, "ours": False, "branch": "stack/s1", "created": "now", "run_id": None}


def kill():
    """The exception the signal's handler raises where the signal lands."""
    return SL.BuildKilled(signal.SIGTERM)


def gh_answers(post, poll=(0, "", "")):
    """gh_api for dispatch_stack: the dispatch POST's answer, then the run-id poll's; an exception is raised."""
    def gh(path, *extra):
        got = post if path.endswith("/dispatches") else poll
        if isinstance(got, BaseException):
            raise got
        return got
    return gh


def running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def stop(pid):
    with contextlib.suppress(OSError):
        os.killpg(pid, signal.SIGKILL)
    with contextlib.suppress(ChildProcessError):
        os.waitpid(pid, 0)


class InProcess(unittest.TestCase):
    """The claim and dispatch windows, the reservation write and the handlers, against the fake ledger; the signal's
    exception is raised where the signal would land."""
    def setUp(self):
        self.ledger = _sandbox.FakeLedger()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.multiple(
            SL, live_redis=lambda: self.ledger, RESERVED=[], member_files=mock.Mock(return_value={1: set()}),
            inflight_stacks=mock.Mock(return_value=[]), red_pending_stacks=mock.Mock(return_value=[])))
        stack.enter_context(mock.patch.object(SL, "DISPATCHED", {}, create=True))   # this build's record
        self.retire = stack.enter_context(mock.patch.object(SL, "retire_branches", return_value=[]))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.st = json.loads(json.dumps(ST))

    def records(self):
        return sorted(self.ledger.sets.get("lg:stacks", ()))

    def killed_after(self, fn):
        """fn, then the signal's exception: the ledger applied the write, its reply was never read."""
        def go(*a, **k):
            fn(*a, **k)
            raise kill()
        return go

    def plan_build(self, cmd_build):
        a = argparse.Namespace(prs=[50], max=8, plan=False, build=True, on=None, dry_run=False, rebuild_red=False,
                               precheck=False, no_precheck=True, no_precheck_targeted="t")
        with mock.patch.object(SL, "cmd_build", cmd_build):
            return SL.plan_build_pass(a)

    def dispatch(self, gh, sleep=None, metadata=None):
        """dispatch_claimed of the claimed stack, with the real dispatch_stack: `gh` answers its gh calls, `sleep`
        (an exception) lands in the run-id poll's wait, `metadata` in the member metadata dispatch."""
        SL.reserve_slot()
        SL.claim_stack(self.st)
        self.assertEqual(self.records(), ["s1"], "the claim replaced the reservation")
        with mock.patch.object(SL, "dispatch_metadata", side_effect=metadata, return_value=[]), \
                mock.patch.object(SL, "declares_input", return_value=False), \
                mock.patch.object(SL, "gh_api", side_effect=gh), mock.patch.object(SL.time, "sleep", side_effect=sleep):
            return SL.dispatch_claimed(self.st)

    def test_a_build_whose_dispatch_is_not_sent_or_is_refused_frees_its_claim_and_retires_the_branch(self):
        """No run exists: a claim with no run holds a slot until its TTL for a stack nothing lands."""
        cases = (("killed before the POST", dict(gh=gh_answers((0, "", "")), metadata=kill()), SL.BuildKilled),
                 ("the POST refused", dict(gh=gh_answers((1, "", "HTTP 403: Resource not accessible"))), SystemExit))
        for name, how, raised in cases:
            with self.subTest(name):
                self.ledger, SL.DISPATCHED = _sandbox.FakeLedger(), {}
                with self.assertRaises(raised):
                    self.dispatch(**how)
                self.assertEqual(self.records(), [])
                self.assertEqual(self.retire.call_args.args[2], SL.UNDISPATCHED_RETIRE_REASON)
                self.assertEqual(SL.DISPATCHED, {})

    def test_a_build_that_ends_once_its_dispatch_post_is_out_keeps_its_claim_and_branch(self):
        """GitHub can create the run before its answer is read. Retired, the claim freed the members for a second run
        beside that one, which nothing recorded: the claim stays until its TTL, as on release (#333)."""
        timed_out = subprocess.TimeoutExpired(["gh", "api", "runs"], SL.GH_STEP_TIMEOUT)
        cases = (("killed in the run-id poll", dict(gh=gh_answers((0, "", "")), sleep=kill()), SL.BuildKilled),
                 ("the poll's read timed out", dict(gh=gh_answers((0, "", ""), timed_out)), subprocess.TimeoutExpired),
                 ("killed during the POST", dict(gh=gh_answers(kill())), SL.BuildKilled),
                 ("the POST answered 502", dict(gh=gh_answers((1, "", "gh: Bad Gateway (HTTP 502)"))), SystemExit),
                 ("the answer lost", dict(gh=gh_answers((1, "", "Post: read: connection reset by peer"))), SystemExit),
                 ("the gh child killed", dict(gh=gh_answers((-9, "", ""))), SystemExit))
        for name, how, raised in cases:
            with self.subTest(name):
                self.ledger, SL.DISPATCHED = _sandbox.FakeLedger(), {}
                self.retire.reset_mock()
                with self.assertRaises(raised) as got:
                    self.dispatch(**how)
                if raised is SystemExit:
                    self.assertEqual(got.exception.code, INFRA_RC, "no verdict about the stack")
                    self.assertIn("stack s1", got.exception.msg)
                    self.assertIn("claim and branch stay", got.exception.msg)
                self.assertEqual(self.records(), ["s1"], "the claim of a run that may be live was released")
                self.retire.assert_not_called()
                self.assertEqual(SL.DISPATCHED, {"id": "s1"})

    def test_a_probe_whose_post_fails_names_its_branch_and_leaves_it_to_the_split_cleanup(self):
        """A probe makes no claim and its -p<m> branch never lapses; the message said both would (#359)."""
        self.st["bisect"] = {"green": 0, "red": 1, "probes": {}, "failing": {}}
        self.st["prs"][0]["merge_sha"] = "e" * 40
        probe = f"{self.st['branch']}-p1"
        with mock.patch.object(SL, "git", return_value=(0, "", "")), mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "declares_input", return_value=False), \
                mock.patch.object(SL, "gh_api", side_effect=gh_answers((1, "", "gh: Bad Gateway (HTTP 502)"))), \
                self.assertRaises(SystemExit) as got:
            SL.probe_start(self.st, 1)
        self.assertEqual(got.exception.code, INFRA_RC)
        self.assertIn(f"may be live on the probe branch {probe}", got.exception.msg)
        self.assertIn("before running --split s1 again", got.exception.msg)
        self.assertIn("stays until the split cleanup", got.exception.msg)
        self.assertNotIn("claim", got.exception.msg)
        self.assertEqual(SL.stack_tips(self.st)[probe], "e" * 40, "--split --cleanup would not delete the branch")
        self.assertIn(probe, SL.scratch_branches(self.st))

    def main_rc(self, step):
        """(exit code, stdout, stderr) of main() for a --build whose dispatch step is `step`."""
        out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), io.StringIO()
        with mock.patch.object(SL, "dispatch", side_effect=step), mock.patch.object(SL, "build_parser"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = SL.main()
            except SystemExit as e:
                rc = e.code
        out.flush()
        return rc, out.buffer.getvalue().decode("utf-8"), err.getvalue()

    def finish(self, gh, **kill_in):
        """main() of a --build that reserved its slot and runs finish_build (the real claim and dispatch, its other
        steps faked): `gh` answers dispatch_stack; `kill_in` {step: exception} raises it where the signal lands."""
        def build(*a):
            SL.reserve_slot()
            return SL.finish_build(self.st, False)
        fakes = {"vet_new_stack": None, "git": (0, "", ""), "save": None, "gate_precheck": True,
                 "dispatch_metadata": [], "declares_input": False, "supersede_older": [], "mark_dispatched": None}
        with contextlib.ExitStack() as stack:
            for name, value in fakes.items():
                stack.enter_context(mock.patch.object(SL, name, side_effect=kill_in.get(name), return_value=value))
            stack.enter_context(mock.patch.object(SL, "gh_api", side_effect=gh))
            stack.enter_context(mock.patch.object(SL.time, "sleep", side_effect=kill_in.get("sleep")))
            return self.main_rc(build)

    def test_a_build_killed_after_its_run_id_is_saved_exits_0_with_its_dispatched_line(self):
        """The stack is in flight and its state file tracks it: 76 said nothing was decided, and landing-loop counted
        a deferred build."""
        rc, out, _ = self.finish(gh_answers((0, '{"workflow_run_id": 77}', "")), mark_dispatched=kill())
        self.assertEqual(rc, 0)
        self.assertIn("stack s1 pushed and dispatched; run 77. --build was then ended by SIGTERM", out)
        self.assertEqual(json.loads(self.ledger.h["lg:stack:s1"]["data"])["run_id"], 77)
        self.retire.assert_not_called()

    def test_a_build_killed_before_its_run_id_is_saved_exits_76_naming_the_stack_whose_claim_stays(self):
        rc, out, err = self.finish(gh_answers((0, "", "")), sleep=kill())
        self.assertEqual(rc, INFRA_RC)
        self.assertNotIn("dispatched; run", out)
        self.assertIn("Stack s1's ci.yml dispatch was sent", err)
        self.assertNotIn("nothing was decided", err)
        self.assertEqual(self.records(), ["s1"])

    def test_a_build_killed_before_its_dispatch_is_sent_exits_76_with_nothing_decided(self):
        rc, _, err = self.finish(gh_answers((0, "", "")), dispatch_metadata=kill())
        self.assertEqual(rc, INFRA_RC)
        self.assertIn("--build ended by SIGTERM after its cleanup; nothing was decided about the stack", err)
        self.assertEqual(self.records(), [])

    def test_a_failed_stop_of_the_interrupted_child_never_replaces_the_kill(self):
        """Stopping the child raised UnicodeDecodeError (its output cut mid-character): an `except ValueError` that
        retries took that for a bad answer, and the kill was gone."""
        coordinator = SL.pc()
        cut = UnicodeDecodeError("utf-8", b"\xc4", 0, 1, "unexpected end of data")
        runs = (("unbounded", coordinator.run_unbounded), ("bounded", lambda cmd: coordinator.run_bounded(cmd, 60)))
        for name, run in runs:
            with self.subTest(name), mock.patch.object(subprocess.Popen, "communicate", side_effect=kill()), \
                    mock.patch.object(coordinator, "stop_child", side_effect=cut), self.assertRaises(SL.BuildKilled):
                run([sys.executable, "-c", "pass"])

    def test_a_timed_out_child_whose_output_ends_mid_character_still_times_out(self):
        """The same strict decode after a timeout's group kill raised UnicodeDecodeError in place of the
        TimeoutExpired that names the step. The timeout starts once the child has written, however long it took to
        start."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ready = Path(tmp.name) / "ready"
        child = [sys.executable, "-c", "import sys, time\nsys.stdout.buffer.write('\\u0101'.encode()[:1])\n"
                 "sys.stdout.flush()\nopen(sys.argv[1], 'w').close()\ntime.sleep(30)", str(ready)]
        communicate = subprocess.Popen.communicate

        def once_written(proc, *a, **k):
            deadline = time.monotonic() + 60
            while not ready.exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            return communicate(proc, *a, **k)
        with mock.patch.object(subprocess.Popen, "communicate", once_written), \
                self.assertRaises(subprocess.TimeoutExpired) as got:
            SL.pc().run_bounded(child, 1)
        self.assertEqual(got.exception.output, "\ufffd", "the cut character is replaced, as _text does")

    def test_a_kill_while_a_regen_recipe_runs_stops_its_process_group(self):
        """The recipe runs in its own session, so the build's signals never reach it: unstopped, it ran with no bound
        after the build was gone, in an export the build's cleanup removed."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pid_file = Path(tmp.name) / "pid"
        recipe = [sys.executable, "-c", "import os, sys, time\nopen(sys.argv[1], 'w').write(str(os.getpid()))\n"
                  "time.sleep(60)", str(pid_file)]

        def wait_point():               # regen_wait's poll: the signal lands once the recipe runs
            if pid_file.exists() and pid_file.read_text(encoding="utf-8"):
                raise kill()
        with mock.patch.object(SL, "refresh_reservation", side_effect=wait_point), self.assertRaises(SL.BuildKilled):
            SL.regen_exec(recipe, tmp.name, {"PATH": os.environ.get("PATH", "")}, tmp.name, limit=30)
        pid = int(pid_file.read_text(encoding="utf-8"))
        self.addCleanup(stop, pid)
        self.assertFalse(running(pid), "the recipe outlived the killed build")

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
        """A test runner (or any in-process caller) gets its own SIGTERM/SIGHUP handling and unraisable hook back."""
        before, hook = {s: signal.getsignal(s) for s in SL.EXIT_SIGNALS}, sys.unraisablehook
        during = []
        step = lambda *a: during.append((signal.getsignal(signal.SIGTERM), sys.unraisablehook is hook)) or 0
        self.assertEqual(self.plan_build(step), 0)
        self.assertEqual(during, [(SL.exit_on_signal, False)])
        self.assertEqual({s: signal.getsignal(s) for s in SL.EXIT_SIGNALS}, before)
        self.assertIs(sys.unraisablehook, hook)
        self.assertEqual(self.records(), [])

    def test_any_other_unraisable_exception_goes_to_the_hook_it_replaced(self):
        seen, unraisable = [], mock.Mock(exc_value=ValueError("a finalizer failed"))
        SL.unraisable_hook(seen.append, unraisable)
        self.assertEqual(seen, [unraisable])

    def test_the_signal_is_neither_a_system_exit_nor_an_exception(self):
        """Every `except SystemExit` / `except Exception` that reads a failed step and goes on lets it through."""
        self.assertFalse(issubclass(SL.BuildKilled, (SystemExit, Exception)))


if __name__ == "__main__":
    unittest.main()
