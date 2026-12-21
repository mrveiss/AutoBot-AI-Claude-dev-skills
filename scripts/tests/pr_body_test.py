"""pr-body (#82): one helper owns PR body create/edit. Bodies come on stdin and are staged in unique per-PR,
per-process files; a body whose Closes/Refs line names another issue is refused before gh is called; edits are
compare-and-swap. A fake `gh` on PATH records every body file it is handed."""
import hashlib, json, os, stat, subprocess, tempfile, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT = str(Path(__file__).resolve().parents[1] / "pr-body")
FAKE_GH = r"""#!/usr/bin/env bash
# fake gh: state in $FAKE_DIR (branch, body, views); pr create/edit append "<body-file>\t<json content>" to calls
d=$FAKE_DIR; echo "$*" >> "$d/argv"
case "$1 $2" in
  "repo view") echo cwd/repo ;;
  "pr view")
    n=$(cat "$d/views" 2>/dev/null || echo 0); echo $((n+1)) > "$d/views"
    if [ -n "${FAKE_CHANGE_AFTER:-}" ] && [ "$n" -ge "$FAKE_CHANGE_AFTER" ]; then cp "$d/body2" "$d/body"; fi
    python3 - "$d" <<'PY'
import json, sys
d = sys.argv[1]
print(json.dumps({"headRefName": open(d + "/branch").read().strip(), "body": open(d + "/body").read()}))
PY
    ;;
  "pr create"|"pr edit")
    while [ $# -gt 0 ]; do [ "$1" = --body-file ] && f=$2; shift; done
    j=$(python3 -c "import sys,json; print(json.dumps(open(sys.argv[1]).read()))" "$f")
    printf '%s\t%s\n' "$f" "$j" >> "$d/calls"
    echo https://example.invalid/pull/1 ;;
esac
"""


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        gh = self.dir / "bin" / "gh"
        gh.parent.mkdir()
        gh.write_text(FAKE_GH, encoding="utf-8")
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
        (self.dir / "branch").write_text("issue-77-thing", encoding="utf-8")
        (self.dir / "body").write_text("old body\nRefs #77", encoding="utf-8")
        path = f"{self.dir / 'bin'}:{os.environ['PATH']}"
        self.env = {**os.environ, "PATH": path, "FAKE_DIR": str(self.dir), "REPO": "o/r"}

    def run_pb(self, args, stdin, **env):
        return subprocess.run(["python3", SCRIPT, *args], input=stdin, capture_output=True, text=True,
                              env={**self.env, **env}, encoding="utf-8")

    def calls(self):
        f = self.dir / "calls"
        lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
        return [(p, json.loads(c)) for p, c in (line.split("\t", 1) for line in lines)]

    def create(self, body, head="issue-77-thing", extra=()):
        return self.run_pb(["create", "--base", "release", "--head", head, "--title", "t", *extra], body)


class Create(Base):
    def test_a_body_naming_the_prs_own_issue_is_published_from_a_private_file(self):
        r = self.create("text\n\nCloses #77\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        (path, content), = self.calls()
        self.assertEqual(content, "text\n\nCloses #77\n")
        self.assertNotEqual(Path(path).name, "body.md")
        self.assertIn("pr-issue-77-thing-", path)
        self.assertFalse(Path(path).exists(), "the staged file is removed after publishing")

    def test_known_bad_a_body_naming_another_issue_is_refused_before_gh_is_called(self):
        r = self.create("This is PR 22380's text\n\nCloses #22380\n")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not this PR's issue #77", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_body_with_no_reference_is_refused(self):
        self.assertEqual(self.create("no references here").returncode, 2)
        self.assertEqual(self.calls(), [])

    def test_a_branch_without_an_issue_needs_the_issue_flag(self):
        self.assertEqual(self.create("Refs #5", head="scratch").returncode, 2)
        self.assertEqual(self.create("Refs #5", head="scratch", extra=("--issue", "5")).returncode, 0)

    def test_an_empty_body_is_refused(self):
        self.assertNotEqual(self.create("  \n").returncode, 0)

    def test_two_concurrent_creates_each_publish_their_own_body(self):
        """The #82 incident: two agents, one shared body.md, one PR got the other's text."""
        jobs = [("issue-1-a", "A text\nCloses #1\n"), ("issue-2-b", "B text\nCloses #2\n")] * 6
        with ThreadPoolExecutor(8) as pool:
            rcs = list(pool.map(lambda j: self.create(j[1], head=j[0]).returncode, jobs))
        self.assertEqual(rcs, [0] * len(jobs))
        got = self.calls()
        self.assertEqual(len(got), len(jobs))
        self.assertEqual(sorted(c for _, c in got), sorted(b for _, b in jobs))
        self.assertEqual(len({p for p, _ in got}), len(jobs), "every publish used its own file")


class Repo(Base):
    def test_the_repo_comes_from_the_flag_then_env_then_the_cwd_repo(self):
        env = {k: v for k, v in self.env.items() if k != "REPO"}
        run = lambda *extra: subprocess.run(["python3", SCRIPT, "get", "9", *extra], input="", env=env,
                                            capture_output=True, text=True, encoding="utf-8")
        run()
        run("--repo", "flag/repo")
        argv = (self.dir / "argv").read_text(encoding="utf-8").splitlines()
        self.assertIn("pr view 9 -R cwd/repo --json body,headRefName", argv)
        self.assertIn("pr view 9 -R flag/repo --json body,headRefName", argv)


class Edit(Base):
    sha = staticmethod(lambda s: hashlib.sha1(s.encode("utf-8")).hexdigest())

    def test_get_prints_the_body_and_its_sha(self):
        r = self.run_pb(["get", "9"], "")
        self.assertEqual(r.stdout, "old body\nRefs #77")
        self.assertIn(f"body-sha: {self.sha('old body' + chr(10) + 'Refs #77')}", r.stderr)

    def test_edit_with_the_sha_that_was_read_publishes(self):
        r = self.run_pb(["edit", "9", "--base-sha", self.sha("old body\nRefs #77")], "new body\nRefs #77")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c for _, c in self.calls()], ["new body\nRefs #77"])

    def test_edit_over_a_body_that_changed_since_it_was_read_is_refused(self):
        r = self.run_pb(["edit", "9", "--base-sha", self.sha("what I read earlier")], "mine\nRefs #77")
        self.assertEqual(r.returncode, 2)
        self.assertIn("changed since it was read", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_edit_refuses_when_the_body_changes_between_the_check_and_the_write(self):
        (self.dir / "body2").write_text("someone else wrote this\nRefs #77", encoding="utf-8")
        sha = self.sha("old body\nRefs #77")
        r = self.run_pb(["edit", "9", "--base-sha", sha], "mine\nRefs #77", FAKE_CHANGE_AFTER="1")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.calls(), [])

    def test_the_hash_of_an_empty_body_is_refused_while_the_pr_has_a_body(self):
        r = self.run_pb(["edit", "9", "--base-sha", hashlib.sha1(b"").hexdigest()], "mine\nRefs #77")
        self.assertEqual(r.returncode, 2)
        self.assertIn("EMPTY body", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_non_ascii_body_survives_the_round_trip(self):
        r = self.create("Rīga \u2014 naïve\n\nCloses #77\n", extra=())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls()[0][1], "Rīga \u2014 naïve\n\nCloses #77\n")

    def test_known_bad_edit_naming_another_issue_is_refused(self):
        r = self.run_pb(["edit", "9", "--base-sha", self.sha("old body\nRefs #77")], "other text\nCloses #22419")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
