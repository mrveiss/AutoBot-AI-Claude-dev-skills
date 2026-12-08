"""ci-cancel (#96): a 409 on an in_progress run with no update for >24h is force-cancelled (orphaned runner); a recent
in_progress run, and an unparseable timestamp, still fail. The gh stub is local: no network."""
import datetime, shutil, stat, subprocess, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "ci-cancel"
GET_INFO = "pull_request\tissue-5"


def stub(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class StaleInProgress(unittest.TestCase):
    def cancel(self, status, updated):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "bin").mkdir()
        calls = tmp / "calls"
        stub(tmp / "bin" / "gh", f'''echo "$*" >> {calls}
case "$*" in
  *"/cancel"*) echo "HTTP 409 Cannot cancel a workflow run that is completed" >&2; exit 1;;
  *"/force-cancel"*) exit 0;;
  *"--jq"*) printf 'issue-5\\tpull_request\\tmrveiss/AutoBot-AI\\n';;
  "api repos/mrveiss/AutoBot-AI/actions/runs/9 -q"*) echo "{status} {updated}";;
  "pr list"*) echo 55;;
esac
''')
        env = {"HOME": str(tmp), "PATH": f"{tmp}/bin:/usr/bin:/bin", "CI_CANCEL_LOG": str(tmp / "log")}
        r = subprocess.run(["bash", str(SCRIPT), "9", "hand", "why", "-", "7"], env=env, capture_output=True, text=True)
        text = calls.read_text(encoding="utf-8")
        return r.returncode, "force-cancel" in text

    @staticmethod
    def ago(hours):
        t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)
        return t.strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_in_progress_older_than_a_day_is_force_cancelled(self):
        self.assertEqual(self.cancel("in_progress", self.ago(30)), (0, True))

    def test_recent_in_progress_still_fails(self):
        self.assertEqual(self.cancel("in_progress", self.ago(2)), (1, False))

    def test_unparseable_timestamp_fails_closed(self):
        self.assertEqual(self.cancel("in_progress", "garbage"), (1, False))

    def test_queued_run_force_cancelled_as_before(self):
        self.assertEqual(self.cancel("queued", self.ago(1)), (0, True))


if __name__ == "__main__":
    unittest.main()
