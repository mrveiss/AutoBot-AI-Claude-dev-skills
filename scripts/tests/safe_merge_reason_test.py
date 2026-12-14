"""#60: safe-merge keeps GitHub's refusal reason and tells a policy/ruleset block from a head race; pr-coordinator
raises one ATTENTION per head for a policy block and stops retrying it. Real bash with stub gh; the coordinator's sh
is faked."""
import importlib.machinery, importlib.util, os, stat, subprocess, tempfile, unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
SHA = "c" * 40


def stub(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class SafeMergeReason(unittest.TestCase):
    def merge(self, stderr="", rc=1):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        s, b = tmp / ".claude" / "scripts", tmp / "bin"
        s.mkdir(parents=True), b.mkdir()
        (tmp / "err").write_text(stderr, encoding="utf-8")
        stub(b / "gh", f'''case "$*" in
  *"pr merge"*) cat {tmp}/err >&2; echo "stdout noise"; exit {rc};;
  *baseRefName*) echo release;;
  "pr view"*) echo {SHA};;
esac
exit 0
''')
        stub(s / "ci-gate", f'echo "#7 {SHA[:9]} GREEN"')
        for name in ("behind-ok", "conflict-scan", "pr-coordinator"):
            stub(s / name, "exit 0")
        env = {**os.environ, "HOME": str(tmp), "PATH": f"{b}:{os.environ['PATH']}"}
        return subprocess.run(["bash", str(SCRIPTS / "safe-merge"), "7"], env=env, capture_output=True, text=True,
                              encoding="utf-8").stdout

    def test_head_race_prints_githubs_first_line(self):
        out = self.merge("Head branch was modified. Review and try the merge again.\nsecond line\n")
        self.assertIn("#7 merge refused: Head branch was modified. Review and try the merge again.", out)
        self.assertNotIn("second line", out)
        self.assertNotIn("BLOCKED", out)

    def test_policy_and_ruleset_refusals_are_distinct(self):
        for err in ("X Pull request is not mergeable: the base branch policy prohibits the merge.",
                    "GraphQL: Repository rule violations found: required review is missing",
                    "Changes must be made through a ruleset: 2 approving reviews are required"):
            out = self.merge(err + "\n")
            self.assertIn("#7 merge BLOCKED by policy: " + err, out)
            self.assertNotIn("merge refused", out)

    def test_silent_failure_still_says_something(self):
        self.assertIn("#7 merge refused: no reason given by gh", self.merge(""))

    def test_success_is_unchanged(self):
        out = self.merge("", rc=0)
        self.assertIn("#7 MERGED at", out)
        self.assertNotIn("refused", out)


class CoordinatorReadsTheDifference(unittest.TestCase):
    def setUp(self):
        ld = importlib.machinery.SourceFileLoader("pc_merge_reason", str(SCRIPTS / "pr-coordinator"))
        self.PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc_merge_reason", ld))
        ld.exec_module(self.PC)
        self.out, self.calls = "", []
        self.PC.sh = lambda *a, **k: (self.calls.append(a), self.out)[1]
        self.p = {"headRefOid": SHA, "headRefName": "b", "owner": "o", "alive": True}

    def land(self, seen):
        log, att = [], []
        self.PC.merge_via_safe_merge(7, self.p, seen, log, att)
        return log, att

    def test_policy_block_raises_attention_once_and_is_not_retried_at_that_head(self):
        self.out = "#7 merge BLOCKED by policy: the base branch policy prohibits the merge."
        seen = {}
        log, att = self.land(seen)
        self.assertEqual([(a["kind"], a["pr"]) for a in att], [("merge-policy-block", 7)])
        self.assertIn("base branch policy", att[0]["reason"])
        self.assertEqual(len(self.calls), 1)
        log, att = self.land(seen)
        self.assertEqual((log, att, len(self.calls)), ([], [], 1))
        self.p = {**self.p, "headRefOid": "d" * 40}
        self.land(seen)
        self.assertEqual(len(self.calls), 2)            # a new head is tried again

    def test_head_race_is_only_logged_and_retried_next_tick(self):
        self.out = "#7 merge refused: Head branch was modified."
        seen = {}
        log, att = self.land(seen)
        self.assertEqual((log, att), ([self.out], []))
        self.land(seen)
        self.assertEqual(len(self.calls), 2)


if __name__ == "__main__":
    unittest.main()
