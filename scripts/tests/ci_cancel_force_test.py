"""ci-cancel (#89): force-cancel fallback on any failed cancel for a queued or stale in_progress run; threshold from
CI_CANCEL_STALE_SECS; the cancel answer is logged; a run GitHub refuses both ways is reported uncancellable once."""
import datetime, shutil, stat, subprocess, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "ci-cancel"


def ago(hours):
    t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class ForceCancel(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "bin").mkdir()

    def cancel(self, status, updated, cancel_ok=False, force_ok=True, env=None):
        gh = self.tmp / "bin" / "gh"
        cancel = "exit 0" if cancel_ok else 'echo "HTTP 409 Cannot cancel a workflow run that is completed" >&2; exit 1'
        force = "exit 0" if force_ok else 'echo "HTTP 409 Cannot force cancel: has not been queued yet" >&2; exit 1'
        gh.write_text(f'''#!/usr/bin/env bash
echo "$*" >> {self.tmp}/calls
case "$*" in
  *"/force-cancel"*) {force};;
  *"/cancel"*) {cancel};;
  *"--jq"*) printf 'issue-5\\tpull_request\\tmrveiss/AutoBot-AI\\n';;
  "api repos/mrveiss/AutoBot-AI/actions/runs/9 -q"*) echo "{status} {updated}";;
esac
''', encoding="utf-8")
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        e = {"HOME": str(self.tmp), "PATH": f"{self.tmp}/bin:/usr/bin:/bin", "CI_CANCEL_LOG": str(self.tmp / "log"),
             **(env or {})}
        r = subprocess.run(["bash", str(SCRIPT), "9", "hand", "why", "-", "7"], env=e, capture_output=True, text=True)
        calls = (self.tmp / "calls").read_text(encoding="utf-8")
        log = (self.tmp / "log").read_text(encoding="utf-8") if (self.tmp / "log").exists() else ""
        return r, calls, log

    def test_success_path_no_fallback(self):
        r, calls, log = self.cancel("in_progress", ago(48), cancel_ok=True)
        self.assertEqual((r.returncode, "force-cancel" in calls, "method=force-cancel" in log), (0, False, False))

    def test_young_in_progress_run_no_fallback(self):
        r, calls, log = self.cancel("in_progress", ago(1))
        self.assertEqual((r.returncode, "force-cancel" in calls, log), (1, False, ""))

    def test_old_in_progress_force_cancelled_and_logged(self):
        r, calls, log = self.cancel("in_progress", ago(48))
        self.assertEqual((r.returncode, "force-cancel" in calls), (0, True))
        self.assertIn("method=force-cancel", log)
        self.assertIn("cancel=[HTTP 409 Cannot cancel a workflow run that is completed]", log)

    def test_threshold_is_env_backed(self):
        r, calls, _ = self.cancel("in_progress", ago(2), env={"CI_CANCEL_STALE_SECS": "3600"})
        self.assertEqual((r.returncode, "force-cancel" in calls), (0, True))

    def test_non_409_cancel_failure_still_falls_back(self):
        r, calls, _ = self.cancel("queued", ago(1))
        self.assertEqual((r.returncode, "force-cancel" in calls), (0, True))

    def test_refused_both_ways_is_uncancellable_and_never_retried(self):
        r, calls, log = self.cancel("queued", ago(1), force_ok=False)
        self.assertEqual((r.returncode, r.stdout.strip()), (4, "uncancellable"))
        self.assertIn("UNCANCELLABLE cancel=[HTTP 409 Cannot cancel", log)
        self.assertIn("force-cancel=[HTTP 409 Cannot force cancel: has not been queued yet]", log)
        before = calls.count("-X POST")
        r2, calls2, _ = self.cancel("queued", ago(1), force_ok=False)
        self.assertEqual((r2.returncode, calls2.count("-X POST")), (4, before))   # second call: no POST at all


if __name__ == "__main__":
    unittest.main()
