"""One gate for every PR-head CI dispatch (owner 2026-12-09: a sync from main needs no CI; CI is required only to
update main): a head behind main is dispatched as it is, never synced for CI's sake; a conflict and a base_sha that
is not an ancestor of the head are still refused; a head that differs from a green pre-flight head only by pure-sync
merges is pre-flight-green (no new dispatch, in pr-coordinator and in scripts/preflight-dispatch)."""
import importlib.machinery, importlib.util, os, stat, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("pr_coordinator_behind", str(SCRIPTS / "pr-coordinator"))
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_behind", loader))
loader.exec_module(PC)
PC.PER_PR_CI = True   # these tests drive the per-PR CI paths: switch on (owner 2026-12-09 default is off)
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

    def test_behind_head_is_dispatched_not_synced(self):
        self.behind = 169
        res, log = self.dispatch()
        self.assertEqual(res, "ok")
        self.assertEqual(self.puts, [])
        self.assertFalse(any("update-branch" in l for l in log))
        self.assertEqual(len(self.posts), 1)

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
        self.status = "diverged"
        p = dict(P, labels={"nodes": []}, title="t", body="b")
        with mock.patch.object(PC, "_decide", return_value="go"):
            PC._dispatch_all(7, p, "issue-7-x", BASE, [], 0, {}, [], [])
        self.assertEqual(self.posts, [])
        self.assertEqual(self.puts, [])


class Carry(unittest.TestCase):
    """pr-coordinator treats a head that is a green pre-flight head plus pure-sync merges as pre-flight-green."""
    def setUp(self):
        self.dispatches, self.carry = [], "c" * 40
        for k, v in dict(PREFLIGHT=True, carried_preflight=lambda n, h: self.carry,
                         dispatch_ci=lambda *a, **k: self.dispatches.append(a) or True).items():
            p = mock.patch.object(PC, k, v)
            p.start()
            self.addCleanup(p.stop)

    def test_carried_head_is_green_and_dispatches_nothing(self):
        seen, log = {}, []
        self.assertFalse(PC.slot_ci_phase(7, P, False, seen, log, []))   # False = on to the landing phase
        self.assertEqual(self.dispatches, [])
        self.assertEqual(PC.preflight_carried(P, seen), self.carry)
        self.assertEqual(PC.ci_gate_text(7, P, seen), "GREEN")
        self.assertTrue(any("pre-flight carried from" in l for l in log))

    def test_carry_is_logged_once_per_head(self):
        seen, log = {}, []
        PC.slot_ci_phase(7, P, False, seen, log, [])
        PC.slot_ci_phase(7, P, False, seen, log, [])
        self.assertEqual(sum("pre-flight carried" in l for l in log), 1)

    def test_no_carry_falls_through_to_the_normal_dispatch(self):
        self.carry = ""
        seen = {}
        with mock.patch.object(PC, "sh", return_value=""):
            PC.slot_ci_phase(7, P, False, seen, [], [])
        self.assertEqual(len(self.dispatches), 1)
        self.assertEqual(PC.preflight_carried(P, seen), "")

    def test_a_behind_head_is_never_updated_for_ci(self):
        self.carry = ""
        self.puts = []
        def sh(*a, **k):
            if "update-branch" in " ".join(a):
                self.puts.append(a)
            return ""
        with mock.patch.object(PC, "sh", side_effect=sh):
            PC.slot_ci_phase(7, P, False, {}, [], [])
        self.assertEqual(self.puts, [])
        self.assertFalse(hasattr(PC, "_update_step"))


class Helper(unittest.TestCase):
    def run_helper(self, behind, mergeable="MERGEABLE", carried=""):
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
            # the carry check is pr-coordinator's: a stub next to a copy of the script under test
            s = Path(d, "scripts")
            s.mkdir()
            for name in ("preflight-dispatch",):
                (s / name).write_text((SCRIPTS / name).read_text(encoding="utf-8"), encoding="utf-8")
                (s / name).chmod(0o755)
            body = (f"#!/usr/bin/env bash\n[ \"$1\" = --preflight-admit ] && exit 0\n"
                    f"[ -n '{carried}' ] && echo {carried}\n[ -n '{carried}' ]\n")
            (s / "pr-coordinator").write_text(body, encoding="utf-8")
            (s / "pr-coordinator").chmod(0o755)
            env = dict(os.environ, PATH=f"{d}:{os.environ['PATH']}", REPO="o/r", PREFLIGHT_DISPATCH_OVERRIDE="1")
            r = subprocess.run([str(s / "preflight-dispatch"), "7"], env=env, capture_output=True, text=True)
            posts = Path(d, "posts").read_text(encoding="utf-8") if Path(d, "posts").exists() else ""
            return r, posts

    def test_helper_does_not_refuse_a_behind_head(self):
        r, posts = self.run_helper(12)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("sync first", r.stdout)
        self.assertIn("workflows/ci.yml/dispatches", posts)

    def test_helper_says_so_and_dispatches_nothing_when_the_preflight_is_carried(self):
        r, posts = self.run_helper(12, carried="d" * 40)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("pre-flight carried from ddddddddd", r.stdout)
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
