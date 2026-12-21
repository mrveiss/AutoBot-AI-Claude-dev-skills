"""drain-parked.sh (#88): the merged/closed PR history only grows, so it is never read as a set. A history longer
than any read ceiling must not kill the script; the open set keeps its ceiling refusal. Real git, a fake `gh`."""
import os, stat, subprocess, tempfile, unittest
from pathlib import Path

SCRIPT = str(Path(__file__).resolve().parents[1] / "drain-parked.sh")
# fake gh: `pr list --state open` answers FAKE_OPEN PRs (honouring --limit); a read of the whole merged/closed history
# (no --head) fails the way a ceiling does; `--head B --state all` answers per branch from FAKE_STATE_<B>.
FAKE_GH = r"""#!/usr/bin/env bash
[ "$1 $2" = "pr list" ] || exit 9
head=""; state=""; lim=30
while [ $# -gt 0 ]; do case "$1" in --head) head=$2;; --state) state=$2;; --limit) lim=$2;; esac; shift; done
if [ -n "$head" ]; then [ "$head" = merged-branch ] && echo MERGED; exit 0; fi
case "$state" in
  open) python3 - "${FAKE_OPEN:-0}" "$lim" <<'PY'
import json, sys
print(json.dumps([{"headRefName": "o%d" % i} for i in range(min(int(sys.argv[1]), int(sys.argv[2])))]))
PY
  ;;
  *) echo "whole $state history requested" >&2; exit 1 ;;
esac
"""


class DrainParked(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        bin_ = self.root / "bin"
        bin_.mkdir()
        gh = bin_ / "gh"
        gh.write_text(FAKE_GH, encoding="utf-8")
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        self.repo = self.root / "repo"
        ident = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        self.git = lambda *a, cwd=None: subprocess.run(["git", *ident, *a], cwd=cwd or self.repo, check=True,
                                                       capture_output=True)
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=self.root)
        self.git("commit", "-q", "--allow-empty", "-m", "base")
        for name in ("parked-branch", "merged-branch"):
            self.git("worktree", "add", "-q", "-b", name, str(self.root / name))
            self.git("commit", "-q", "--allow-empty", "-m", f"work on {name}", cwd=self.root / name)
        self.env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "DRAIN_BASE": "main"}

    def run_script(self, **env):
        return subprocess.run(["bash", SCRIPT, "--json"], cwd=self.repo, capture_output=True, text=True,
                              env={**self.env, **env}, encoding="utf-8")

    def test_a_merged_history_longer_than_any_ceiling_does_not_kill_the_script(self):
        r = self.run_script(FAKE_OPEN="3")                 # the fake refuses every whole-history read
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("parked-branch", r.stdout)
        self.assertNotIn("merged-branch", r.stdout)       # its PR merged: a rebase leftover, not parked work

    def test_the_open_set_still_refuses_a_result_that_reached_the_ceiling(self):
        r = self.run_script(FAKE_OPEN="12", GH_PR_LIST_MAX="10")
        self.assertEqual(r.returncode, 1)
        self.assertIn("reached its limit", r.stderr)


if __name__ == "__main__":
    unittest.main()
