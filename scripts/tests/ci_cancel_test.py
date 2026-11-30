"""ci-cancel (dev-skills #90): refuses main/release and push/schedule/release runs; the guard uses the run's REAL branch/event/repo (one GET), never the caller's."""
import json, shutil, stat, subprocess, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "ci-cancel"


def stub(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _run(branch, event, repo):
    return {"head_branch": branch, "event": event, "head_repository": None if repo is None else {"full_name": repo}}


MINE = "mrveiss/AutoBot-AI"
RUNS = {
    5: _run("issue-5", "pull_request", MINE),
    6: _run("main", "push", MINE),
    7: _run("main", "pull_request", "someone/AutoBot-AI"),
    8: _run("main", "pull_request", MINE),
    9: _run(None, "push", MINE),                 # null head_branch
    10: _run("issue-5", None, MINE),             # null event
    11: _run("main", "pull_request", None),      # null head_repository on main
    12: _run("issue-5", "schedule", MINE),
    13: _run("issue-5", "release", MINE),
    14: _run("release", "pull_request", MINE),
    15: _run("issue-5", "pull_request", None),   # null head_repository off main: not protected by the repo rule
    16: _run(None, "pull_request", MINE),        # null head_branch on a PR event
}


class CiCancel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # jq is a hard dependency of ci-cancel: without it the refusal tests would pass vacuously
        if not shutil.which("jq"):
            raise RuntimeError("jq is required by ci-cancel and these tests; install it")

    def cancel(self, *args, env_event=None):
        """Returns (exit code, gh calls, ci-cancels.log lines)."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        (tmp / "bin").mkdir()
        calls, log = tmp / "gh.calls", tmp / "cancels.log"
        (tmp / "runs").mkdir()
        for rid, run in RUNS.items():
            (tmp / "runs" / f"{rid}.json").write_text(json.dumps(run), encoding="utf-8")
        # the stub serves the sample run JSON and applies the caller's REAL --jq filter with jq, so the filter and the read line are exercised
        stub(tmp / "bin" / "gh", f'''echo "$*" >> {calls}
filter=
args=("$@")
for i in "${{!args[@]}}"; do [ "${{args[$i]}}" = "--jq" ] && filter=${{args[$((i+1))]}}; done
case "$*" in
  "api repos/mrveiss/AutoBot-AI/actions/runs/"*)
    f={tmp}/runs/$(echo "$2" | sed 's|.*/runs/||').json
    [ -f "$f" ] && jq -r "$filter" "$f";;
  "pr list"*) echo 55;;
esac
''')
        env = {"HOME": str(tmp), "PATH": f"{tmp}/bin:/usr/bin:/bin", "CI_CANCEL_LOG": str(log)}
        if env_event:
            env["CI_CANCEL_EVENT"] = env_event
        r = subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True)
        self.out = r
        return (r.returncode, calls.read_text().splitlines() if calls.exists() else [],
                log.read_text().splitlines() if log.exists() else [])

    def posts(self, calls):
        return [c for c in calls if "-X POST" in c]

    def test_refuses_main_and_release_branches(self):
        for run, b in (("8", "main"), ("14", "release")):
            rc, calls, log = self.cancel(run, "hand", "why", b, "-", "pull_request")
            self.assertEqual(rc, 3, b)
            self.assertEqual(self.posts(calls), [], b)
            self.assertIn("REFUSED", log[0])

    def test_caller_supplied_branch_and_event_are_not_trusted(self):
        rc, calls, log = self.cancel("6", "hand", "why", "feature", "7", "workflow_dispatch")   # run 6 is really main/push
        self.assertEqual((rc, self.posts(calls)), (3, []))
        self.assertEqual(len(calls), 1, calls)            # the GET only
        self.assertIn("REFUSED", log[0])
        self.assertEqual(log[0].split("\t")[2], "main")   # logged with the real branch

    def test_caller_event_env_is_not_trusted(self):
        rc, calls, _ = self.cancel("6", "hand", "why", "feature", "7", env_event="pull_request")
        self.assertEqual((rc, self.posts(calls)), (3, []))

    def test_same_repo_main_pr_run_refused_fork_main_cancellable(self):
        rc, calls, _ = self.cancel("8", "hand", "why", "x", "7", "pull_request")
        self.assertEqual((rc, self.posts(calls)), (3, []))
        rc, calls, log = self.cancel("7", "hand", "why", "x", "7", "pull_request")   # a fork PR whose head is named main
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.posts(calls)), 1)
        self.assertEqual(log[0].split("\t")[2], "main")

    def test_refuses_push_schedule_release_events(self):
        # run 6 is really push; schedule/release are covered by the guard's case on the looked-up event
        rc, calls, log = self.cancel("6", "hand", "why", "issue-1", "7", "pull_request")
        self.assertEqual((rc, self.posts(calls)), (3, []))
        self.assertTrue(log[0].endswith("\tpush"), log)

    def test_schedule_and_release_events_refused(self):
        for run, ev in (("12", "schedule"), ("13", "release")):
            rc, calls, log = self.cancel(run, "hand", "why", "issue-5", "7", "pull_request")
            self.assertEqual((rc, self.posts(calls)), (3, []), ev)
            self.assertTrue(log[0].endswith("\t" + ev), log)

    def test_null_branch_event_or_repo_on_main_refused(self):
        for run in ("9", "10", "11", "16"):   # null head_branch (push and PR), null event, null head_repository on main
            rc, calls, log = self.cancel(run, "hand", "why", "issue-5", "7", "pull_request")
            self.assertEqual((rc, self.posts(calls)), (3, []), run)
            self.assertIn("REFUSED", log[0])

    def test_null_head_repository_off_main_is_cancellable(self):
        rc, calls, _ = self.cancel("15", "hand", "why", "issue-5", "7", "pull_request")
        self.assertEqual((rc, len(self.posts(calls))), (0, 1))

    def test_unknown_run_fails_closed(self):
        rc, calls, _ = self.cancel("1", "hand", "why", "issue-1", "7", "pull_request")   # lookup returns nothing
        self.assertEqual((rc, self.posts(calls)), (3, []))

    def test_two_calls_when_pr_given(self):
        rc, calls, log = self.cancel("5", "ci-priority", "why", "issue-5", "55", "pull_request")
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 2, calls)            # GET run, cancel POST
        self.assertIn("-X POST", calls[1])
        self.assertTrue(log[0].endswith("\tpull_request"), log)
        self.assertEqual(log[0].split("\t")[1:6], ["5", "issue-5", "55", "ci-priority", "why"])   # old columns unchanged

    def test_no_pr_marker_skips_pr_lookup(self):
        rc, calls, _ = self.cancel("5", "pr-coordinator", "why", "issue-5", "-", "pull_request")
        self.assertEqual((rc, len(calls)), (0, 2))        # "-" = no PR: no `gh pr list`

    def test_missing_args_look_up_pr_too(self):
        rc, calls, log = self.cancel("5", "hand", "why")
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 3, calls)            # run lookup, pr list, POST
        self.assertEqual(log[0].split("\t")[2:4], ["issue-5", "55"])


if __name__ == "__main__":
    unittest.main()
