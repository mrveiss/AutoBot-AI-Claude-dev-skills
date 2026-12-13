"""#185 / #186: one bounded runner, per-step deadlines in --land, ordered progress lines, a detached conflict scan and a
leased branch delete. Behavioural: real child processes for the runner and the scan, a real bash run of conflict-scan
against a local origin; gh and the stack state are faked."""
import contextlib, importlib.machinery, importlib.util, io, os, shutil, signal, subprocess, tempfile, time, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


PC = load("pr_coordinator_dl", "pr-coordinator")
SL = load("stack_land_dl", "stack-land")


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_for(path, secs=10):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if path.exists() and path.read_text(encoding="utf-8").strip():
            return path.read_text(encoding="utf-8").strip()
        time.sleep(0.05)
    raise AssertionError(f"{path} never written")


class Runner(unittest.TestCase):
    """pr-coordinator.sh_rc(timeout=): the one runner for every bounded call."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_a_timeout_kills_the_whole_process_group_and_leaves_no_orphan(self):
        pidfile = Path(self.tmp.name) / "grandchild.pid"
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            PC.sh_rc("sh", "-c", f"sleep 300 & echo $! > {pidfile}; wait", timeout=1)
        self.assertLess(time.monotonic() - started, 30)
        pid = int(wait_for(pidfile))
        end = time.monotonic() + 5
        while alive(pid) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(alive(pid), "the grandchild survived the group kill")

    def test_a_call_inside_its_deadline_returns_like_an_unbounded_one(self):
        self.assertEqual(PC.sh_rc("sh", "-c", "echo out; echo err >&2; exit 3", timeout=20), (3, "out", "err"))
        self.assertEqual(PC.sh_rc("sh", "-c", "echo out"), (0, "out", ""))

    def test_every_git_call_runs_without_a_credential_prompt(self):
        for kw in ({}, {"timeout": 20}):
            rc, out, _ = PC.sh_rc("git", "-c", "alias.p=!echo prompt=$GIT_TERMINAL_PROMPT", "p", **kw)
            self.assertEqual((rc, out), (0, "prompt=0"))

    def test_the_read_budget_is_still_checked_for_a_bounded_call(self):
        saved = PC.READ_DEADLINE[0]
        self.addCleanup(PC.READ_DEADLINE.__setitem__, 0, saved)
        PC.READ_DEADLINE[0] = time.monotonic() - 1
        with self.assertRaises(PC.ReadBudgetSpent):
            PC.sh_rc("true", timeout=5)

    def test_a_gh_call_is_still_counted(self):
        before = PC.API_CALLS["n"]
        with mock.patch.object(PC, "run_bounded", return_value=(0, "", "")):
            PC.sh_rc("gh", "api", "x", timeout=5)
        self.assertEqual(PC.API_CALLS["n"], before + 1)


class FakePC:
    """Stands in for the pr-coordinator module: records calls, raises TimeoutExpired for a command containing a
    marker in `hang`."""
    def __init__(self, test):
        self.t = test

    def sh_rc(self, *a, **kw):
        self.t.calls.append((a, kw))
        if any(m in " ".join(a) for m in self.t.hang):
            raise subprocess.TimeoutExpired(list(a), kw.get("timeout"))
        return (0, "ok", "")


class LandBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "scripts").mkdir()
        self.scan_stub("exit 0")
        self.calls, self.hang, self.push = [], set(), (0, "", "")
        self.st = {"id": "s1", "branch": "stack/s1", "tip": "tiptip", "tip_tree": "treeX", "base": "base",
                   "prs": [{"pr": n, "head": f"h{n}", "tree": "treeX"} for n in (1, 2)], "landed": []}
        patches = {"load": lambda sid: self.st, "ensure_scratch": lambda: None, "live_main": lambda: "base",
                   "run_info": lambda st: ("completed", "success", "tiptip", ""), "save": lambda st: None,
                   "pr_facts": lambda n: {"headRefOid": f"h{n}", "labels": [{"name": "land-next"}]},
                   "check_pr": lambda n, f=None, metadata=False: [], "git": self.fake_git,
                   "_PC": [FakePC(self)], "STATE": self.root, "S": self.root / "scripts",
                   "SCAN_LOGS": self.root / "conflict-scan", "SCAN_SCRATCH": self.root / "scan",
                   "MAIN_CHECKOUT": self.root / "main"}
        for k, v in patches.items():
            p = mock.patch.object(SL, k, v)
            p.start()
            self.addCleanup(p.stop)

    def scan_stub(self, body):
        stub = self.root / "scripts" / "conflict-scan"
        stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        stub.chmod(0o755)

    def fake_git(self, *a, **k):
        self.calls.append((("git",) + a, k))
        if a[0] in self.hang:
            raise subprocess.TimeoutExpired(["git", *a], k.get("timeout"))
        return self.push if a[0] == "push" else (0, "treeX", "")

    def land(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = SL.cmd_land("s1")
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def pushes(self):
        return [a for a, _ in self.calls if a[:2] == ("git", "push")]


class CleanupDeadlines(LandBase):
    def test_a_cleanup_timeout_is_a_named_warning_and_rc_stays_zero(self):
        self.hang = {"unhold ci-slot:1", "push"}
        rc, out, _ = self.land()
        self.assertEqual(rc, 0)
        self.assertEqual(self.st["landed"], [1, 2])
        self.assertIn("WARNING: cleanup step timed out", out)
        self.assertIn("unhold ci-slot:1", out)
        self.assertIn("git push --delete stack/s1", out)
        self.assertIn("unheld #2", out)                         # a later step still ran after the timeout
        self.assertIn("scan started", out)

    def test_every_cleanup_subprocess_carries_a_deadline(self):
        self.land()
        names = ("fetch", "rev-parse", "unhold", "push")
        for call, kw in self.calls:
            if any(n in " ".join(call) for n in names) or call[:3] == ("gh", "pr", "merge"):
                self.assertIsNotNone(kw.get("timeout"), call)
        self.assertEqual({kw["timeout"] for c, kw in self.calls if "unhold" in c}, {SL.UNHOLD_STEP_TIMEOUT})
        self.assertEqual({kw["timeout"] for c, kw in self.calls if c[:2] == ("git", "push")}, {SL.PUSH_STEP_TIMEOUT})

    def test_a_timed_out_tree_check_skips_cleanup_with_a_warning_not_a_die(self):
        calls_before = len(self.calls)
        slow = []
        with mock.patch.object(SL, "cleanup_main_tree", side_effect=subprocess.TimeoutExpired(["git", "fetch"], 60)):
            self.assertIsNone(SL.land_cleanup(self.st, [], slow))
        self.assertEqual(len(slow), 1)
        self.assertIn("cleanup tree check", slow[0])
        self.assertEqual(len(self.calls), calls_before)         # nothing was unheld or deleted on an unchecked tree

    def test_a_timeout_before_any_merge_is_a_named_die_and_nothing_merged(self):
        self.hang = {"--findings-gate"}
        rc, _, err = self.land()
        self.assertEqual(rc, 1)
        self.assertIn("refused by gate step-timeout", err)
        self.assertIn("nothing merged", err)
        self.assertFalse([a for a, _ in self.calls if a[:3] == ("gh", "pr", "merge")])

    def test_a_merge_call_that_times_out_is_refused_by_name_and_not_recorded(self):
        self.hang = {"pr merge"}
        rc, out, _ = self.land()
        self.assertEqual(rc, 1)
        self.assertEqual(self.st["landed"], [])
        self.assertIn("refused by gate merge", out)
        self.assertIn("timed out after", out)

    def test_the_deadlines_come_from_the_environment(self):
        env = {"STACK_LAND_GIT_TIMEOUT": "3", "STACK_LAND_PUSH_TIMEOUT": "4", "STACK_LAND_UNHOLD_TIMEOUT": "5",
               "STACK_LAND_GH_TIMEOUT": "6"}
        with mock.patch.dict(os.environ, env):
            mod = load("stack_land_dl_env", "stack-land")
        self.assertEqual((mod.GIT_STEP_TIMEOUT, mod.PUSH_STEP_TIMEOUT, mod.UNHOLD_STEP_TIMEOUT, mod.GH_STEP_TIMEOUT),
                         (3.0, 4.0, 5.0, 6.0))


class Progress(LandBase):
    def test_progress_lines_appear_in_step_order(self):
        rc, out, _ = self.land()
        self.assertEqual(rc, 0)
        marks = ["merged #1 (", "merged #2 (", "unheld #1", "unheld #2", "branch deleted", "scan started",
                 "LANDED: [1, 2]"]
        at = [out.find(m) for m in marks]
        self.assertNotIn(-1, at, out)
        self.assertEqual(at, sorted(at))

    def test_an_already_gone_branch_is_a_noop_with_its_own_line(self):
        self.push = (1, "", "error: unable to delete 'stack/s1': remote ref does not exist")
        rc, out, _ = self.land()
        self.assertEqual(rc, 0)
        self.assertIn("branch already gone", out)
        self.assertNotIn("branch deleted", out)

    def test_main_makes_stdout_line_buffered(self):
        with mock.patch.object(SL.sys, "stdout") as so, mock.patch.object(SL, "build_parser") as bp:
            bp.return_value.parse_args.return_value = mock.Mock(plan=0, build=0, status=0, land=0, split=0,
                                                                precheck_only=0, precheck_targeted=0)
            bp.return_value.error.side_effect = SystemExit(2)
            with self.assertRaises(SystemExit):
                SL.main()
        so.reconfigure.assert_called_once_with(line_buffering=True)


class LeasedDelete(LandBase):
    def test_the_stack_branch_is_deleted_leased_on_the_recorded_tip(self):
        self.land()
        self.assertEqual(self.pushes(), [("git", "push", "origin", "--force-with-lease=refs/heads/stack/s1:tiptip",
                                          "--delete", "stack/s1")])

    def test_a_moved_ref_is_left_alone_with_a_named_warning(self):
        self.push = (1, "", "! [rejected] stack/s1 (stale info)")
        rc, out, _ = self.land()
        self.assertEqual(rc, 1)
        self.assertIn("git push --delete stack/s1: moved since the check (lease rejected), left alone", out)
        self.assertNotIn("branch deleted", out)

    def test_delete_branches_keeps_its_contract(self):
        self.push = (1, "", "remote ref does not exist")
        self.assertEqual(SL.delete_branches(["a"], {"a": "t"}), [])
        self.push = (1, "", "stale info")
        moved = ["a: moved since the check (lease rejected), left alone"]
        self.assertEqual(SL.delete_branches(["a"], {"a": "t"}), moved)
        self.push = (1, "", "denied")
        self.assertEqual(SL.delete_branches(["a"]), ["a: denied"])


class DetachedScan(LandBase):
    def test_the_scan_is_detached_the_lock_is_free_and_the_land_rc_is_untouched(self):
        pidfile, envfile = self.root / "scan.pid", self.root / "scan.env"
        self.scan_stub(f'echo $$ > {pidfile}\necho "$CONFLICT_SCAN_SCRATCH" > {envfile}\nsleep 300')
        lock = SL.try_lock()
        self.assertIsNotNone(lock)
        started = time.monotonic()
        slow = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            SL.start_scan(self.st, slow)
        self.assertLess(time.monotonic() - started, 5)           # did not wait for the 300 s scan
        pid = int(wait_for(pidfile))
        self.addCleanup(lambda: alive(pid) and os.killpg(pid, signal.SIGKILL))
        self.assertEqual(slow, [])
        self.assertNotEqual(os.getsid(pid), os.getsid(0))        # its own session
        self.assertEqual(wait_for(envfile), str(self.root / "scan"))   # its own scratch repo, not a checkout
        logs = list((self.root / "conflict-scan").glob("*-s1.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn(str(logs[0]), out.getvalue())
        lock.close()
        again = SL.try_lock()
        self.assertIsNotNone(again, "the detached scan inherited the stack lock")
        again.close()

    def test_a_failing_scan_never_changes_the_land_rc(self):
        self.scan_stub("echo CONFLICT '#9' ; exit 7")
        rc, out, _ = self.land()
        self.assertEqual(rc, 0)
        self.assertIn("scan started", out)
        log = next((self.root / "conflict-scan").glob("*-s1.log"))
        self.assertEqual(wait_for(log).splitlines(), ["CONFLICT #9"])   # its CONFLICT lines land in its own log

    def test_a_scan_that_cannot_start_is_a_named_note_not_a_failure(self):
        slow = []
        with mock.patch.object(SL.subprocess, "Popen", side_effect=OSError("no nice")):
            SL.start_scan(self.st, slow)
        self.assertEqual(slow, ["conflict-scan not started: no nice"])


class ConflictScanScript(unittest.TestCase):
    """The real bash script against a local origin: its own scratch repo, bounded calls, no prompt."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.script = self.root / "conflict-scan"
        shutil.copy(SCRIPTS / "conflict-scan", self.script)
        self.stub(self.root / "ledger", "echo pr 5 owner-x")
        self.stub(self.bin / "gh", "echo '5 pr-branch'")
        self.origin = self.make_origin()
        self.decoy = self.root / "caller"
        self.git(self.decoy.parent, "init", "-q", str(self.decoy))
        self.env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "CONFLICT_SCAN_URL": str(self.origin),
                    "CONFLICT_SCAN_SCRATCH": str(self.root / "scratch" / "repo")}

    def stub(self, path, body):
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def git(self, cwd, *a):
        ident = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        return subprocess.run(["git", *ident, "-C", str(cwd), *a], check=True, capture_output=True, text=True).stdout

    def make_origin(self):
        work = self.root / "work"
        self.git(self.root, "init", "-q", "-b", "main", str(work))
        (work / "a.txt").write_text("base\n", encoding="utf-8")
        self.git(work, "add", "a.txt")
        self.git(work, "commit", "-qm", "base")
        self.git(work, "checkout", "-qb", "pr-branch")
        (work / "a.txt").write_text("pr side\n", encoding="utf-8")
        self.git(work, "commit", "-qam", "pr")
        self.git(work, "checkout", "-q", "main")
        (work / "a.txt").write_text("main side\n", encoding="utf-8")
        self.git(work, "commit", "-qam", "main moved")
        bare = self.root / "origin.git"
        self.git(self.root, "clone", "-q", "--bare", str(work), str(bare))
        return bare

    def run_scan(self, **extra):
        return subprocess.run(["bash", str(self.script)], cwd=self.decoy, env={**self.env, **extra},
                              capture_output=True, text=True, timeout=120)

    def test_a_conflicting_pr_is_listed_in_the_scratch_repo_and_the_callers_checkout_is_untouched(self):
        r = self.run_scan()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CONFLICT #5", r.stdout)
        self.assertIn("owner=owner-x pr-branch :: a.txt", r.stdout)
        self.assertIn("1 of 1 open PRs conflict with main", r.stdout)
        self.assertTrue((self.root / "scratch" / "repo" / ".git").exists())
        self.assertEqual(sorted(p.name for p in (self.decoy / ".git").iterdir() if p.name == "FETCH_HEAD"), [])
        self.assertEqual(self.git(self.decoy, "for-each-ref"), "")

    def test_a_hung_fetch_ends_in_a_named_failure_within_the_deadline_with_no_prompt(self):
        real = shutil.which("git")
        marker = self.root / "prompt.txt"
        self.stub(self.bin / "git", f'echo "$GIT_TERMINAL_PROMPT" >> {marker}\n'
                                    f'case " $* " in *" fetch "*) exec sleep 60;; esac\nexec {real} "$@"')
        started = time.monotonic()
        r = self.run_scan(CONFLICT_SCAN_GIT_TIMEOUT="1")
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(r.returncode, 3)
        self.assertIn("fetch of main failed or timed out after 1s", r.stderr)
        self.assertEqual(set(marker.read_text(encoding="utf-8").split()), {"0"})

    def test_a_hung_gh_call_ends_in_a_named_failure(self):
        self.stub(self.bin / "gh", "exec sleep 60")
        r = self.run_scan(CONFLICT_SCAN_GH_TIMEOUT="1")
        self.assertEqual(r.returncode, 3)
        self.assertIn("gh pr list failed or timed out after 1s", r.stderr)


if __name__ == "__main__":
    unittest.main()
