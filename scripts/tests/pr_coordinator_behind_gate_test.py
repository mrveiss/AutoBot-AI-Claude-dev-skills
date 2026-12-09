"""One gate for every PR-head CI dispatch (dev-skills #129, owner 2026-12-09): a head behind main is synced
(update-branch) and NOT dispatched this tick; a base_sha that is not an ancestor of the head is refused;
scripts/preflight-dispatch refuses a behind head with exit 2."""
import importlib.machinery, importlib.util, os, stat, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("pr_coordinator_behind", str(SCRIPTS / "pr-coordinator"))
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_behind", loader))
loader.exec_module(PC)
HEAD, BASE = "a" * 40, "b" * 40
P = {"number": 7, "headRefOid": HEAD, "headRefName": "issue-7-x", "isCrossRepository": False}


class Gate(unittest.TestCase):
    def setUp(self):
        PC.TICK.clear()
        self.behind, self.status, self.puts, self.posts = 0, "ahead", [], []
        for k, v in dict(DRY=False, sh=self.sh, sh_rc=self.sh_rc, main_sha=lambda: "").items():
            p = mock.patch.object(PC, k, v)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(PC.TICK.clear)

    def sh(self, *a, **k):
        j = " ".join(a)
        if "update-branch" in j:
            self.puts.append(j)
        if j.endswith("...main --jq .ahead_by"):
            return str(self.behind)
        if j.endswith("--jq .status"):
            return self.status
        return ""

    def sh_rc(self, *a):
        if any("/dispatches" in x for x in a):
            self.posts.append(" ".join(a))
        return 0, "{}", ""

    def dispatch(self, wf="ci.yml", **kw):
        log = []
        return PC.dispatch_workflow(7, P, wf, "issue-7-x", "k", BASE, "", {}, log, [], **kw), log

    def test_behind_head_syncs_and_does_not_dispatch(self):
        self.behind = 169
        res, log = self.dispatch()
        self.assertEqual(res, "behind")
        self.assertEqual(len(self.puts), 1)
        self.assertTrue(any("update-branch #7" in l for l in log))
        self.assertEqual(self.posts, [])

    def test_zero_behind_head_dispatches(self):
        res, _ = self.dispatch()
        self.assertEqual(res, "ok")
        self.assertEqual(self.puts, [])
        self.assertEqual(len(self.posts), 1)

    def test_conflicting_head_gets_no_dispatch_and_one_page_per_head(self):
        self.behind = 4
        p, seen, att = dict(P, mergeable="CONFLICTING"), {}, []
        for _ in range(2):
            self.assertEqual(PC.dispatch_workflow(7, p, "ci.yml", "r", "k", BASE, "", seen, [], att), "conflict")
        self.assertEqual((self.posts, self.puts, len(att)), ([], [], 1))
        self.assertEqual(att[0]["kind"], "conflict")

    def test_unknown_mergeability_waits_and_mergeable_dispatches(self):
        p = dict(P, mergeable="UNKNOWN")
        self.assertEqual(PC.dispatch_workflow(7, p, "ci.yml", "r", "k", BASE, "", {}, [], []), "unknown")
        self.assertEqual(self.posts, [])
        p["mergeable"] = "MERGEABLE"
        self.assertEqual(PC.dispatch_workflow(7, p, "ci.yml", "r", "k", BASE, "", {}, [], []), "ok")

    def test_non_ancestor_base_is_refused(self):
        self.status = "diverged"
        res, log = self.dispatch()
        self.assertEqual(res, "bad-base")
        self.assertEqual(self.posts, [])
        self.assertTrue(any("not an ancestor" in l for l in log))

    def test_unreadable_ancestry_is_refused(self):
        self.status = ""
        self.assertEqual(self.dispatch()[0], "bad-base")

    def test_release_check_skips_the_behind_sync_but_not_the_base_check(self):
        self.behind = 5
        self.assertEqual(self.dispatch("pr-template-check.yml", sync=False)[0], "ok")
        self.assertEqual(self.puts, [])
        self.status = "behind"
        self.assertEqual(self.dispatch("pr-template-check.yml", sync=False)[0], "bad-base")

    def test_dispatch_all_stops_at_the_first_refusal(self):
        self.behind = 3
        p = dict(P, labels={"nodes": []}, title="t", body="b")
        with mock.patch.object(PC, "_decide", return_value="go"):
            PC._dispatch_all(7, p, "issue-7-x", BASE, [], 0, {}, [], [])
        self.assertEqual(self.posts, [])
        self.assertEqual(len(self.puts), 1)       # one update-branch, not one per workflow


class Helper(unittest.TestCase):
    def run_helper(self, behind, mergeable="MERGEABLE"):
        with tempfile.TemporaryDirectory() as d:
            gh = Path(d, "gh")
            gh.write_text(f"""#!/usr/bin/env bash
case "$*" in
  "pr view"*mergeable*) echo {mergeable} ;;
  "pr view"*) printf '{HEAD}\\tissue-7-x\\tfalse\\tbug,land-next\\n' ;;
  *"compare/main..."*) echo {BASE} ;;
  *"...main"*) echo {behind} ;;
  *"-X POST"*) echo "$*" >> "{d}/posts" ;;
esac
""", encoding="utf-8")
            gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
            env = dict(os.environ, PATH=f"{d}:{os.environ['PATH']}", REPO="o/r")
            r = subprocess.run([str(SCRIPTS / "preflight-dispatch"), "7"], env=env, capture_output=True, text=True)
            posts = Path(d, "posts").read_text(encoding="utf-8") if Path(d, "posts").exists() else ""
            return r, posts

    def test_helper_refuses_a_behind_head(self):
        r, posts = self.run_helper(12)
        self.assertEqual(r.returncode, 2)
        self.assertIn("behind=12: sync first", r.stdout)
        self.assertEqual(posts, "")

    def test_helper_refuses_conflicting_and_unknown(self):
        for m in ("CONFLICTING", "UNKNOWN"):
            r, posts = self.run_helper(0, m)
            self.assertEqual((r.returncode, posts), (2, ""))
        self.assertIn("conflict: resolve before CI", self.run_helper(0, "CONFLICTING")[0].stdout)

    def test_helper_dispatches_three_workflows_when_not_behind(self):
        r, posts = self.run_helper(0)
        self.assertEqual(r.returncode, 0, r.stderr)
        for wf in ("ci.yml", "no-commit-trailers.yml", "pr-blocking-findings.yml"):
            self.assertIn(f"repos/o/r/actions/workflows/{wf}/dispatches", posts)
        self.assertIn("inputs[tier]=preflight", posts)
        self.assertIn(f"inputs[base_sha]={BASE}", posts)
        self.assertIn("inputs[pr_number]=7", posts)


if __name__ == "__main__":
    unittest.main()
