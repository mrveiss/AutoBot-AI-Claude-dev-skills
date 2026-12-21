"""gh-pr-list-all.sh (#88): a fixed `gh pr list --limit N` under-reads once the queue outgrows N. The helper reads the
whole set, and refuses (non-zero, a message on stderr, no partial output) when the result reaches its ceiling. A fake
`gh` honours --limit exactly like the real one, so a queue larger than the limit really is truncated."""
import json, os, stat, subprocess, tempfile, unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
FAKE_GH = """#!/usr/bin/env bash
# fake `gh pr list ... --limit N --json F`: FAKE_PRS open PRs, truncated at N like the real command
[ "$1 $2" = "pr list" ] || exit 9
while [ $# -gt 0 ]; do [ "$1" = --limit ] && lim=$2; shift; done
total=${FAKE_PRS:?}; n=$(( total < lim ? total : lim ))
python3 -c "import json,sys; print(json.dumps([{'number': i} for i in range(1, int(sys.argv[1]) + 1)]))" "$n"
"""


class Helper(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        gh = Path(tmp.name) / "gh"
        gh.write_text(FAKE_GH, encoding="utf-8")
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        self.env = {**os.environ, "PATH": f"{tmp.name}:{os.environ['PATH']}"}

    def call(self, prs, max_=None, filt=".[].number"):
        env = {**self.env, "FAKE_PRS": str(prs)}
        if max_:
            env["GH_PR_LIST_MAX"] = str(max_)
        src = f'. "{SCRIPTS}/gh-pr-list-all.sh"; gh_pr_list_all "$1" --state open --json number'
        return subprocess.run(["bash", "-c", src, "_", filt], capture_output=True, text=True, env=env, encoding="utf-8")

    def test_more_prs_than_the_old_fixed_limit_are_all_returned(self):
        out = self.call(450)                                    # old scripts stopped at 100 / 200 / 300
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(len(out.stdout.split()), 450)

    def test_a_result_that_reaches_the_ceiling_is_refused_not_truncated(self):
        out = self.call(150, max_=100)                          # 150 open, ceiling 100: gh returns exactly 100
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stdout, "")
        self.assertIn("reached its limit", out.stderr)

    def test_a_queue_exactly_at_the_ceiling_cannot_be_told_from_a_truncated_one(self):
        self.assertEqual(self.call(100, max_=100).returncode, 1)
        self.assertEqual(self.call(99, max_=100).returncode, 0)

    def test_branch_refresh_exits_non_zero_instead_of_reporting_nothing_behind(self):
        env = {**self.env, "FAKE_PRS": "150", "GH_PR_LIST_MAX": "100"}
        r = subprocess.run(["bash", str(SCRIPTS / "branch-refresh")], capture_output=True, text=True, env=env,
                           encoding="utf-8")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertNotIn("updated:", r.stdout)
        self.assertIn("open-PR list unavailable", r.stderr)

    def test_no_script_keeps_a_fixed_pr_list_limit(self):
        mine = ["backlog-governor.sh", "branch-refresh", "branch-refresh-all", "ci-priority", "ci-watch",
                "conflict-scan", "drain-parked.sh", "pr-graph", "pr-tag"]   # drain-parked: the open set only
        for name in mine:
            text = (SCRIPTS / name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"gh pr list[^\n]*--limit", name)
            self.assertIn("gh_pr_list_all", text, name)


if __name__ == "__main__":
    unittest.main()


class BranchRefreshAll(unittest.TestCase):
    def test_a_failed_pr_list_exits_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            gh = Path(tmp) / "gh"
            gh.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
            gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
            env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}
            res = subprocess.run(["bash", str(SCRIPTS / "branch-refresh-all"), "--apply"], env=env,
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 1)

    def test_a_failed_ls_remote_exits_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in (("gh", "echo '[]'\n"), ("git", "exit 128\n")):
                f = Path(tmp) / name
                f.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
                f.chmod(f.stat().st_mode | stat.S_IXUSR)
            env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}
            res = subprocess.run(["bash", str(SCRIPTS / "branch-refresh-all"), "--apply"], env=env,
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 1)
