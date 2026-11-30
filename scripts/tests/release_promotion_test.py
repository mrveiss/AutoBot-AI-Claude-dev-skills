"""Release promotion (owner 2026-11-30, dev-skills #90): a base=release PR promotes a main commit whose CI already passed.
ci-gate judges it by main's own ci.yml push run, safe-merge skips behind-ok for it, pr-coordinator gives it no CI slot or
CI dispatch but dispatches release's required checks and merges it through safe-merge when ci-gate is GREEN."""
import importlib.machinery, importlib.util, os, stat, subprocess, tempfile, unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
GATE, SAFE = SCRIPTS / "ci-gate", SCRIPTS / "safe-merge"
SHA = "c" * 40
META = ["No open blocks-merge issues reference this PR", "No commit trailers"]


def stub(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class CiGateRelease(unittest.TestCase):
    def verdict(self, compare="ahead", main_runs=(("completed", "success"),), meta_state="success", base="release"):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        b, s = tmp / "bin", tmp / ".claude" / "scripts"
        b.mkdir(), s.mkdir(parents=True)
        runs = "".join(f"{st}\\t{c}\\n" for st, c in main_runs)
        checks = "".join(f"{i}\\t{n}\\tcompleted\\t{meta_state}\\n" for i, n in enumerate(META, 1))
        log = tmp / "gh.log"
        stub(b / "gh", f'''echo "$*" >> {log}
case "$*" in
  "pr view"*headRefOid*) echo '{{"headRefOid":"{SHA}","state":"OPEN","isDraft":false,"baseRefName":"{base}"}}';;
  "pr view"*mergeable*) echo MERGEABLE;;
  *compare/*) echo {compare};;
  *workflows/ci.yml/runs*) printf '{runs}';;
  *branches/release/protection*) printf '%s\\n' "{META[0]}" "{META[1]}";;
  *required_status_checks*) printf '%s\\n' smoke-test;;
  *check-runs*) printf '{checks}';;
  *) exit 0;;
esac
''')
        stub(b / "redis-cli", "exit 0")
        stub(s / "behind-ok", "exit 0")
        env = {"PATH": f"{b}:/usr/bin:/bin", "HOME": str(tmp)}
        out = subprocess.run(["bash", str(GATE), "7"], env=env, capture_output=True, text=True, encoding="utf-8").stdout
        self.calls = log.read_text(encoding="utf-8")
        return out

    def test_green_when_head_is_main_main_ci_passed_and_release_checks_pass(self):
        v = self.verdict()
        self.assertTrue(v.strip().endswith("GREEN"), v)
        self.assertNotIn("smoke-test", v)
        self.assertIn("branch=main&event=push", self.calls)    # a run on release must not count

    def test_green_when_head_equals_main_tip(self):
        self.assertTrue(self.verdict(compare="identical").strip().endswith("GREEN"))

    def test_red_when_main_ci_failed(self):
        v = self.verdict(main_runs=(("completed", "failure"),))
        self.assertIn("RED main-ci-failed", v)

    def test_wait_when_main_ci_in_progress(self):
        v = self.verdict(main_runs=(("in_progress", ""),))
        self.assertIn("WAIT main-ci-in-progress", v)

    def test_wait_when_main_ci_has_not_started(self):
        self.assertIn("WAIT main-ci-run-not-found", self.verdict(main_runs=()))

    def test_red_when_head_is_not_on_main(self):
        for cmp in ("diverged", "behind"):    # extra commits riding along, or main is behind the head
            v = self.verdict(compare=cmp)
            self.assertIn("RED head-not-on-main", v, cmp)
            self.assertNotIn("workflows/ci.yml", self.calls)

    def test_red_when_a_release_metadata_check_failed(self):
        self.assertIn("RED release-checks", self.verdict(meta_state="failure"))

    def test_non_release_base_still_uses_main_contexts(self):
        v = self.verdict(base="main")
        self.assertNotIn("GREEN", v)
        self.assertNotIn("workflows/ci.yml", self.calls)


class SafeMergeRelease(unittest.TestCase):
    def run_merge(self, base):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        s, b = tmp / ".claude" / "scripts", tmp / "bin"
        s.mkdir(parents=True), b.mkdir()
        log = tmp / "log"
        stub(b / "gh", f'''echo "gh $*" >> {log}
case "$*" in *baseRefName*) echo {base};; "pr view"*) echo {SHA};; esac
exit 0
''')
        stub(s / "ci-gate", f'echo "#7 {SHA[:9]} GREEN"')
        stub(s / "behind-ok", f'echo "behind-ok called" >> {log}; echo "#7 UPDATE behind=3"')
        stub(s / "conflict-scan", "exit 0")
        stub(s / "pr-coordinator", "exit 0")
        env = {**os.environ, "HOME": str(tmp), "PATH": f"{b}:{os.environ['PATH']}"}
        out = subprocess.run(["bash", str(SAFE), "7"], env=env, capture_output=True, text=True).stdout
        return out, log.read_text(encoding="utf-8")

    def test_release_promotion_merges_without_behind_ok_and_pins_the_head(self):
        out, calls = self.run_merge("release")
        self.assertIn("MERGED", out)
        self.assertNotIn("behind-ok called", calls)
        self.assertIn(f"--match-head-commit {SHA}", calls)

    def test_main_pr_still_needs_behind_ok(self):
        out, calls = self.run_merge("main")
        self.assertIn("SKIP behind", out)
        self.assertNotIn("pr merge", calls)


class CoordinatorRelease(unittest.TestCase):
    def setUp(self):
        loader = importlib.machinery.SourceFileLoader("pc_release", str(SCRIPTS / "pr-coordinator"))
        self.PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc_release", loader))
        loader.exec_module(self.PC)
        self.calls, self.gate, self.runs = [], f"#7 {SHA[:9]} GREEN", []
        PC = self.PC
        PC.DRY, PC.dispatch_enabled = False, lambda: True
        PC.merge_base = lambda p: "d" * 40
        PC.dispatched_runs = lambda sha: self.runs
        PC.sh = self.sh
        PC.sh_rc = lambda *a: (self.calls.append(a) or (0, "", ""))

    def sh(self, *a):
        self.calls.append(a)
        return self.gate if a[0].endswith("ci-gate") else "merged"

    def pr(self, **kw):
        return {"number": 7, "headRefName": "main", "headRefOid": SHA, "baseRefName": "release", "title": "t", "body": "b",
                "isDraft": False, "mergeable": "MERGEABLE", "labels": {"nodes": []}, "reviewThreads": {"nodes": []}, **kw}

    class R:
        def exists(self, k): return False

    def tick(self, p):
        log = []
        self.PC.release_promotion_phase([p], self.R(), {}, log, [])
        return log

    def posted(self):
        return [next(x for x in c if "/dispatches" in x).split("/")[-2] for c in self.calls if any("/dispatches" in x for x in c)]

    def test_dispatches_only_the_two_release_checks_never_ci(self):
        self.tick(self.pr())
        self.assertEqual(sorted(self.posted()), ["no-commit-trailers.yml", "pr-blocking-findings.yml"])
        self.assertNotIn("ci.yml", self.posted())

    def test_green_gate_merges_through_safe_merge(self):
        self.tick(self.pr())
        self.assertTrue(any(c[0].endswith("safe-merge") and c[1] == "7" for c in self.calls))

    def test_wait_or_red_gate_does_not_merge(self):
        for self.gate in (f"#7 {SHA[:9]} WAIT main-ci-in-progress", f"#7 {SHA[:9]} RED head-not-on-main"):
            self.calls.clear()
            self.assertTrue(any("release #7" in l for l in self.tick(self.pr())))
            self.assertFalse(any(c[0].endswith("safe-merge") for c in self.calls))

    def test_unresolved_thread_blocks_merge_not_dispatch(self):
        self.tick(self.pr(reviewThreads={"nodes": [{"isResolved": False}]}))
        self.assertTrue(self.posted())
        self.assertFalse(any(c[0].endswith("safe-merge") for c in self.calls))

    def test_non_release_and_draft_prs_are_ignored(self):
        self.tick(self.pr(baseRefName="main"))
        self.tick(self.pr(isDraft=True))
        self.assertEqual(self.calls, [])

    def test_no_slot_for_a_manual_hold_either(self):
        p = self.pr(number=7)
        self.assertTrue(self.PC.is_release_promotion(p))
        self.assertFalse(self.PC.is_release_promotion(dict(p, baseRefName="main")))


if __name__ == "__main__":
    unittest.main()
