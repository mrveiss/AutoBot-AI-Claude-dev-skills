"""ci-cancel (dev-skills #90): refuses main/release and push/schedule/release runs; no lookup when the caller passes branch, PR, event."""
import stat, subprocess, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "ci-cancel"


def stub(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class CiCancel(unittest.TestCase):
    def cancel(self, *args, env_event=None):
        """Returns (exit code, gh calls, ci-cancels.log lines)."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        (tmp / "bin").mkdir()
        calls, log = tmp / "gh.calls", tmp / "cancels.log"
        stub(tmp / "bin" / "gh", f'''echo "$*" >> {calls}
case "$*" in
  "api repos/mrveiss/AutoBot-AI/actions/runs/5 "*) printf 'issue-5\\tpull_request';;
  "api repos/mrveiss/AutoBot-AI/actions/runs/6 "*) printf 'main\\tpush';;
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
        for b in ("main", "release"):
            rc, calls, log = self.cancel("1", "hand", "why", b, "-", "pull_request")
            self.assertEqual(rc, 3, b)
            self.assertEqual(self.posts(calls), [], b)
            self.assertIn("REFUSED", log[0])

    def test_refuses_push_schedule_release_events(self):
        for e in ("push", "schedule", "release"):
            rc, calls, log = self.cancel("1", "hand", "why", "issue-1", "7", e)
            self.assertEqual((rc, self.posts(calls)), (3, []), e)
            self.assertTrue(log[0].endswith(f"\t{e}"), log)

    def test_refuses_via_lookup_when_caller_passes_nothing(self):
        rc, calls, _ = self.cancel("6", "hand", "why")
        self.assertEqual((rc, self.posts(calls)), (3, []))

    def test_unknown_event_fails_closed(self):
        rc, calls, _ = self.cancel("1", "hand", "why", "issue-1", "7")   # no event, lookup returns nothing for run 1
        self.assertEqual((rc, self.posts(calls)), (3, []))

    def test_no_lookup_when_branch_pr_event_given(self):
        rc, calls, log = self.cancel("5", "ci-priority", "why", "issue-5", "55", "pull_request")
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 1, calls)            # the cancel POST only
        self.assertIn("-X POST", calls[0])
        self.assertTrue(log[0].endswith("\tpull_request"), log)
        self.assertEqual(log[0].split("\t")[1:6], ["5", "issue-5", "55", "ci-priority", "why"])   # old columns unchanged

    def test_no_pr_marker_skips_pr_lookup(self):
        rc, calls, _ = self.cancel("5", "pr-coordinator", "why", "issue-5", "-", "pull_request")
        self.assertEqual((rc, len(calls)), (0, 1))

    def test_event_from_env_var(self):
        rc, calls, _ = self.cancel("5", "hand", "why", "issue-5", "55", env_event="pull_request")
        self.assertEqual((rc, len(calls)), (0, 1))

    def test_missing_args_look_up_once_each(self):
        rc, calls, log = self.cancel("5", "hand", "why")
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 3, calls)            # run lookup, pr list, POST
        self.assertEqual(log[0].split("\t")[2:4], ["issue-5", "55"])


if __name__ == "__main__":
    unittest.main()
