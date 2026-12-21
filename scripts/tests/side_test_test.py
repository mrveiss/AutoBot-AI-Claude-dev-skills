"""scripts/side-test (#98): argument and refusal logic with ssh/git mocked."""
import importlib.machinery, importlib.util, io, json, os, subprocess, tempfile, unittest
from unittest import mock
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "side-test")


def load():
    loader = importlib.machinery.SourceFileLoader("side_test", PATH)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("side_test", loader))
    loader.exec_module(mod)
    return mod


ST = load()
REAL_GIT = ST.git
REAL_REQ_HASH = ST.req_hash
TRACKED = ["a/x.py", "a/x_test.py", "a/y.py", "a/test_z.py", "repo_tests/r_test.py", "d/one_test.py", "d/two_test.py"]
BOT = ST.BOT_EMAIL
CHECKED_SHA = "c0ffee0123456789"


class FakeGit(unittest.TestCase):
    def setUp(self):
        self.changed, self.log, self.ssh = [], [], []
        self.origin, self.gh_prs, self.gh_rc = "git@github.com:mrveiss/AutoBot-AI.git", [], 0
        ST.git = self.git
        self.addCleanup(setattr, ST, "git", REAL_GIT)
        self.addCleanup(setattr, ST, "check_provenance", ST.check_provenance)
        ST.check_provenance = lambda wt, branch: self.provenance(branch)
        self.addCleanup(setattr, ST.subprocess, "run", subprocess.run)
        ST.subprocess.run = self.run_ssh
        os.environ.update(SIDE_TEST_HOST="h", SIDE_TEST_USER="u", SIDE_TEST_KEY="k", SIDE_TEST_OWNER_EMAIL="me@x",
                          SIDE_TEST_CONFIG="/nonexistent/side-test.env")     # a developer's own config never leaks in

    def git(self, wt, *a, check=True):
        if a[0] == "diff":
            return "\n".join(self.changed)
        if a[0] == "ls-files":
            return "\n".join(TRACKED)
        if a[0] == "log":
            return "\n".join(self.log)
        if a[:2] == ("remote", "get-url"):
            return self.origin
        if a[0] == "rev-parse" and a[1].endswith("^{tree}"):
            return "tree-of-" + a[1][:-len("^{tree}")]
        return "main"

    def provenance(self, branch):
        if self.refuse_provenance:
            raise ST.Refused("provenance")
        return CHECKED_SHA

    refuse_provenance = False

    def run_ssh(self, *a, **k):
        if a[0][0] == "gh":
            return type("R", (), {"returncode": self.gh_rc, "stdout": json.dumps(self.gh_prs)})()
        self.ssh.append(a)
        return type("R", (), {"returncode": 0})()


class Targets(FakeGit):
    def test_no_args_and_no_changed_tests_is_refused(self):
        self.changed = ["README.md"]
        with self.assertRaisesRegex(ST.Refused, "full suite"):
            ST.resolve_targets(".", [], 25)

    def test_default_is_changed_tests_plus_sibling(self):
        self.changed = ["a/x.py", "a/y.py", "d/one_test.py"]
        self.assertEqual(ST.resolve_targets(".", [], 25), ["a/x_test.py", "d/one_test.py"])

    def test_explicit_repo_tests_file_is_allowed(self):
        self.assertEqual(ST.resolve_targets(".", ["repo_tests/r_test.py"], 25), ["repo_tests/r_test.py"])

    def test_repo_tests_directory_is_refused(self):
        for arg in ("repo_tests", "repo_tests/"):
            with self.assertRaisesRegex(ST.Refused, "directory target"):
                ST.resolve_targets(".", [arg], 25)

    def test_repo_tests_files_still_count_against_the_cap(self):
        with self.assertRaisesRegex(ST.Refused, "exceed"):
            ST.resolve_targets(".", ["repo_tests/r_test.py", "d/one_test.py"], 1)

    def test_directory_above_the_cap_is_refused(self):
        with self.assertRaisesRegex(ST.Refused, "exceed"):
            ST.resolve_targets(".", ["d"], 1)
        self.assertEqual(ST.resolve_targets(".", ["d"], 2), ["d/one_test.py", "d/two_test.py"])

    def test_unknown_target_is_refused(self):
        with self.assertRaisesRegex(ST.Refused, "no tracked test files"):
            ST.resolve_targets(".", ["nope_test.py"], 25)


class Authors(FakeGit):
    def test_returns_the_provenance_checked_sha(self):
        self.log = ["a1|me@x|p1"]
        self.assertEqual(ST.check_authors("."), CHECKED_SHA)

    def test_a_failing_branch_diff_leaves_nothing_remote(self):
        with mock.patch.object(ST, "history_patch", side_effect=ST.Refused("git diff failed")), \
                mock.patch.object(ST.subprocess, "Popen") as pop, self.assertRaises(ST.Refused):
            ST.upload(".", "root", "bdir", CHECKED_SHA)
        pop.assert_not_called()
        self.assertEqual(self.ssh, [])

    def test_there_is_one_upload_and_its_trap_removes_the_patch_too(self):
        import re
        self.assertEqual(len(re.findall(r"^def upload\(", Path(ST.__file__).read_text(encoding="utf-8"), re.M)), 1)
        calls = []

        class Arc:
            stdout = io.BytesIO()

            def __init__(self, cmd, **kw):
                pass

            def wait(self):
                return 0
        with mock.patch.object(ST, "history_patch", return_value=b""), mock.patch.object(ST.subprocess, "Popen", Arc), \
                mock.patch.object(ST.subprocess, "run",
                                  side_effect=lambda cmd, **kw: (calls.append(cmd), mock.Mock(returncode=0))[1]):
            ST.upload(".", "root", "bdir", CHECKED_SHA)
        self.assertIn("bdir.patch", calls[0][-1])      # the cleanup trap names the patch beside the work dir

    def test_pip_args_are_quoted_word_by_word(self):
        s = ST.remote_script("r", "b", "k", ["q.txt"], ["a_test.py"], 60, "t", "--index-url x; touch /pwn")
        self.assertIn("pip install -q --index-url 'x;' touch /pwn", s)
        self.assertNotIn("pip install -q --index-url x; touch", s)

    def test_upload_archives_the_checked_sha_not_head(self):
        argv = []

        class Arc:
            stdout = io.BytesIO()

            def __init__(self, cmd, **kw):
                argv.extend(cmd)

            def wait(self):
                return 0

        self.addCleanup(setattr, ST.subprocess, "Popen", subprocess.Popen)
        ST.subprocess.Popen = Arc
        with mock.patch.object(ST, "history_patch", return_value=b"") as hp:
            ST.upload(".", "root", "bdir", CHECKED_SHA)
        self.assertEqual(argv[-2:], ["archive", CHECKED_SHA])
        self.assertEqual(hp.call_args.args[1], CHECKED_SHA)           # the diff is the checked sha's too
        self.assertEqual(len(self.ssh), 2)                           # the archive, then the branch diff

    def test_owner_only_passes(self):
        self.log = ["a1|me@x|p1", "b2|ME@x|p1"]
        ST.check_authors(".")

    def test_foreign_author_refused(self):
        self.log = ["a1|me@x|p1", "c3|evil@y|p1"]
        with self.assertRaisesRegex(ST.Refused, "c3"):
            ST.check_authors(".")

    def test_bot_may_author_only_a_merge(self):
        self.log = [f"a1|{BOT}|p1 p2"]
        ST.check_authors(".")
        self.log = [f"a1|{BOT}|p1"]
        with self.assertRaises(ST.Refused):
            ST.check_authors(".")

    def test_forged_owner_email_on_a_cross_repo_pr_is_refused(self):
        """The author email is spoofable: a fork PR whose commits claim the owner's email is still a fork."""
        self.log = ["a1|me@x|p1"]
        self.gh_prs = [{"isCrossRepository": True, "headRepositoryOwner": {"login": "evil"}}]
        with self.assertRaisesRegex(ST.Refused, "fork pull request"):
            ST.check_authors(".")

    def test_provenance_refusal_stops_the_run(self):
        self.log, self.refuse_provenance = ["a1|me@x|p1"], True
        with self.assertRaisesRegex(ST.Refused, "provenance"):
            ST.check_authors(".")

    def test_same_repo_pr_branch_passes(self):
        self.log = ["a1|me@x|p1"]
        self.gh_prs = [{"isCrossRepository": False, "headRepositoryOwner": {"login": "mrveiss"}}]
        ST.check_authors(".")

    def test_unreadable_pr_list_fails_closed(self):
        self.gh_rc = 1
        with self.assertRaisesRegex(ST.Refused, "cannot read"):
            ST.check_authors(".")

    def test_origin_must_be_the_owner_repo(self):
        for url in ("git@github.com:evil/AutoBot-AI.git", "https://github.com/mrveiss/AutoBot-AI-fork"):
            self.origin = url
            with self.assertRaisesRegex(ST.Refused, "origin is not"):
                ST.check_authors(".")
        self.origin = "https://github.com/mrveiss/AutoBot-AI"
        ST.check_authors(".")

    def test_origin_url_is_anchored_on_the_host(self):
        for url in ("https://evil.example/github.com/mrveiss/AutoBot-AI", "https://notgithub.com/mrveiss/AutoBot-AI"):
            self.origin = url
            with self.assertRaisesRegex(ST.Refused, "origin is not"):
                ST.check_authors(".")
        for url in ("https://u:tok@github.com/mrveiss/AutoBot-AI.git", "ssh://git@github.com/mrveiss/AutoBot-AI"):
            self.origin = url
            ST.check_authors(".")


class Provenance(unittest.TestCase):
    """The trust boundary against REAL git repositories (a bare `origin`, a bare `fork`, one working clone)."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        ident = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "me@x", "GIT_COMMITTER_NAME": "t",
                 "GIT_COMMITTER_EMAIL": "me@x", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        patch = mock.patch.dict(os.environ, ident)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(setattr, ST, "git", ST.git)
        ST.git = REAL_GIT
        self.origin, self.fork, self.wt = (self.tmp / n for n in ("origin.git", "fork.git", "wt"))
        for bare in (self.origin, self.fork):
            self.sh("init", "-q", "--bare", "-b", "main", str(bare))
        self.sh("clone", "-q", str(self.origin), str(self.wt))
        self.sh("remote", "add", "fork", str(self.fork), cwd=self.wt)
        self.commit("base")
        self.sh("push", "-q", "origin", "main", cwd=self.wt)
        self.sh("fetch", "-q", "origin", cwd=self.wt)

    def sh(self, *a, cwd=None):
        r = subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, f"git {a}: {r.stderr}")
        return r.stdout.strip()

    def commit(self, name):
        (self.wt / f"{name}.txt").write_text(name, encoding="utf-8")
        self.sh("add", ".", cwd=self.wt)
        self.sh("commit", "-q", "-m", name, cwd=self.wt)

    def fork_commit(self, branch="feature"):
        """A commit made by someone else in their own clone and pushed to the fork only (never seen by origin)."""
        other = self.tmp / "other"
        self.sh("clone", "-q", str(self.origin), str(other))
        (other / "evil.txt").write_text("evil", encoding="utf-8")
        self.sh("add", ".", cwd=other)
        self.sh("commit", "-q", "-m", "evil", cwd=other)
        self.sh("push", "-q", str(self.fork), f"HEAD:{branch}", cwd=other)

    def check(self, branch):
        ST.check_provenance(self.wt, branch)

    def owner_branch(self, name="topic"):
        self.sh("checkout", "-q", "-b", name, "main", cwd=self.wt)
        self.commit("owner")
        self.sh("push", "-q", "origin", name, cwd=self.wt)
        self.sh("fetch", "-q", "origin", cwd=self.wt)

    def test_owner_pushed_branch_passes(self):
        self.owner_branch()
        self.check("topic")

    def test_unpushed_local_commits_are_refused_until_pushed(self):
        self.owner_branch()
        self.commit("more")
        with self.assertRaisesRegex(ST.Refused, "push first"):
            self.check("topic")
        self.sh("push", "-q", "origin", "topic", cwd=self.wt)
        self.sh("fetch", "-q", "origin", cwd=self.wt)
        self.check("topic")

    def fork_to_fetch_head(self):
        self.owner_branch()
        self.fork_commit()
        self.sh("fetch", "-q", str(self.fork), "feature", cwd=self.wt)       # FETCH_HEAD only, no ref

    def test_cherry_pick_of_a_fork_commit_is_refused(self):
        self.fork_to_fetch_head()
        self.sh("cherry-pick", "FETCH_HEAD", cwd=self.wt)
        with self.assertRaisesRegex(ST.Refused, "push first"):
            self.check("topic")

    def test_fork_branch_rebased_onto_topic_then_forced_over_it_is_refused(self):
        self.fork_to_fetch_head()
        self.sh("checkout", "-q", "-b", "tmp", "FETCH_HEAD", cwd=self.wt)
        self.sh("rebase", "-q", "topic", cwd=self.wt)
        self.sh("branch", "-q", "-f", "topic", "tmp", cwd=self.wt)
        self.sh("checkout", "-q", "topic", cwd=self.wt)
        with self.assertRaisesRegex(ST.Refused, "push first"):
            self.check("topic")

    def test_ff_merge_of_a_fork_commit_then_amend_is_refused(self):
        self.fork_to_fetch_head()
        self.sh("reset", "-q", "--hard", "main", cwd=self.wt)
        self.sh("merge", "-q", "--ff-only", "FETCH_HEAD", cwd=self.wt)
        self.sh("commit", "-q", "--amend", "--no-edit", cwd=self.wt)
        with self.assertRaisesRegex(ST.Refused, "push first"):
            self.check("topic")

    def test_local_merge_of_main_passes_once_pushed(self):
        self.owner_branch()
        self.sh("checkout", "-q", "main", cwd=self.wt)
        self.commit("main2")
        self.sh("checkout", "-q", "topic", cwd=self.wt)
        self.sh("merge", "-q", "--no-edit", "main", cwd=self.wt)
        self.sh("push", "-q", "origin", "topic", cwd=self.wt)
        self.sh("fetch", "-q", "origin", cwd=self.wt)
        self.check("topic")

    def test_fork_fetched_into_a_new_local_name_is_refused(self):
        self.fork_commit()
        self.sh("fetch", "-q", "fork", "feature:zzz", cwd=self.wt)
        self.sh("checkout", "-q", "zzz", cwd=self.wt)
        with self.assertRaisesRegex(ST.Refused, "origin/zzz does not exist"):
            self.check("zzz")

    def test_fork_fetched_into_a_name_colliding_with_an_origin_branch_is_refused(self):
        self.owner_branch()
        self.fork_commit()
        self.sh("checkout", "-q", "main", cwd=self.wt)
        self.sh("fetch", "-q", str(self.fork), "+feature:topic", cwd=self.wt)  # by URL: (b) alone
        self.sh("checkout", "-q", "topic", cwd=self.wt)
        with self.assertRaisesRegex(ST.Refused, "push first"):
            self.check("topic")

    def test_fast_forward_merge_of_a_fork_branch_is_refused(self):
        self.owner_branch()
        self.fork_commit()
        self.sh("fetch", "-q", str(self.fork), "feature:foreign", cwd=self.wt)  # by URL: (b) alone
        self.sh("checkout", "-q", "-b", "ff", "main", cwd=self.wt)
        self.sh("push", "-q", "origin", "ff", cwd=self.wt)
        self.sh("fetch", "-q", "origin", cwd=self.wt)
        self.sh("merge", "-q", "--ff-only", "foreign", cwd=self.wt)
        with self.assertRaisesRegex(ST.Refused, "push first"):
            self.check("ff")

    def test_reset_to_a_fork_commit_is_refused(self):
        self.owner_branch()
        self.fork_commit()
        self.sh("fetch", "-q", str(self.fork), "feature:foreign", cwd=self.wt)  # by URL: (b) alone
        self.sh("reset", "-q", "--hard", "foreign", cwd=self.wt)
        with self.assertRaisesRegex(ST.Refused, "push first"):
            self.check("topic")

    def test_commit_reachable_from_a_pull_ref_is_refused(self):
        self.owner_branch()
        self.commit("unpushed")
        self.sh("push", "-q", "origin", "topic", cwd=self.wt)
        self.sh("fetch", "-q", "origin", cwd=self.wt)
        self.sh("update-ref", "refs/pull/9/head", "HEAD", cwd=self.wt)
        with self.assertRaisesRegex(ST.Refused, "refs/pull/9/head"):
            self.check("topic")

    def test_pull_ref_fetched_from_a_fork_is_refused(self):
        self.fork_commit()
        self.sh("fetch", "-q", "fork", "feature:refs/pull/9/head", cwd=self.wt)
        self.owner_branch()
        self.sh("merge", "-q", "--no-edit", "refs/pull/9/head", cwd=self.wt)
        with self.assertRaises(ST.Refused):
            self.check("topic")

    def test_commit_reachable_from_a_fork_remote_ref_is_refused(self):
        self.owner_branch()
        self.commit("unpushed")
        self.sh("push", "-q", "origin", "topic", cwd=self.wt)
        self.sh("fetch", "-q", "origin", cwd=self.wt)
        self.sh("update-ref", "refs/remotes/fork/feature", "HEAD", cwd=self.wt)
        with self.assertRaisesRegex(ST.Refused, "refs/remotes/fork/feature"):
            self.check("topic")


class Config(FakeGit):
    def test_missing_ssh_env_is_refused(self):
        del os.environ["SIDE_TEST_HOST"]
        with self.assertRaisesRegex(ST.Refused, "SIDE_TEST_HOST"):
            ST.run(["."])

    def test_remote_script_times_out_and_names_files(self):
        s = ST.remote_script("r", "br", "abc", ["req.txt"], ["a/x_test.py"], 60, "t")
        self.assertIn("timeout 60", s)
        self.assertIn("-m pytest -q", s)
        self.assertIn("a/x_test.py", s)
        self.assertIn("trap cleanup EXIT", s)

    def test_remote_script_quotes_every_value_and_keeps_home_outside_the_quotes(self):
        s = ST.remote_script("r o'ot", "b;rm -rf ~", "k$(x)", ["d ir/req.txt"], ["a b/x_test.py; id"], 60, "t")
        self.assertIn("\"$HOME\"/'r o'\"'\"'ot'/venvs/'k$(x)'", s)
        self.assertIn("'b;rm -rf ~'", s)
        self.assertIn("'a b/x_test.py; id'", s)
        self.assertIn("cd \"$HOME\"/'r o'\"'\"'ot'/work/'b;rm -rf ~'/'d ir'", s)
        self.assertNotIn("\"$HOME/", s)                 # never `$HOME/<unquoted value>` inside double quotes

    def test_venv_build_dir_is_per_run(self):
        a = ST.remote_script("r", "br-1", "key", ["q.txt"], ["a_test.py"], 60, "t")
        b = ST.remote_script("r", "br-2", "key", ["q.txt"], ["a_test.py"], 60, "t")
        self.assertIn("venvs/key.tmp-br-1", a)
        self.assertNotIn("key.tmp-br-1", b)
        self.assertNotIn("'key.tmp'", a)
        self.assertIn("mv -T", a)

    def test_ssh_uses_only_the_named_identity(self):
        self.assertEqual(ST.ssh_base()[:5], ["ssh", "-i", "k", "-o", "IdentitiesOnly=yes"])

    def test_dry_run_never_calls_ssh(self):
        self.log, self.changed = [], ["a/x.py"]
        ST.req_hash = lambda wt, reqs: "h"
        self.assertEqual(ST.run([".", "--dry"]), 0)
        self.assertEqual(self.ssh, [])

    def test_branch_dir_is_sanitised_and_carries_a_hash_suffix(self):
        self.assertRegex(ST.branch_dir("."), r"^main-[0-9a-f]{8}$")
        ST.git = lambda wt, *a, **k: "a/b"
        x = ST.branch_dir(".")
        ST.git = lambda wt, *a, **k: "a_b"
        self.assertNotEqual(x, ST.branch_dir("."))           # same sanitised name, different branch, different dir

    def test_each_run_gets_its_own_work_dir(self):
        dirs = []
        with mock.patch.object(ST, "req_hash", lambda wt, reqs: "h"), \
                mock.patch.object(ST, "upload", lambda *a: None), \
                mock.patch.object(ST, "remote_script", lambda root, bdir, *a: dirs.append(bdir) or ""):
            ST.run([".", "a/x_test.py"])
            ST.run([".", "a/x_test.py"])
        self.assertEqual(len(set(dirs)), 2)


class ConfigFile(FakeGit):
    """#107: the target and every other SIDE_TEST_* variable may come from one config file outside the repo."""
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = Path(self.tmp.name) / "side-test.env"
        os.environ["SIDE_TEST_CONFIG"] = str(self.cfg)
        for k in ("SIDE_TEST_HOST", "SIDE_TEST_USER", "SIDE_TEST_KEY"):
            del os.environ[k]

    def test_a_session_with_no_environment_reaches_the_configured_host(self):
        self.cfg.write_text("# the one target\nSIDE_TEST_HOST=h1\nSIDE_TEST_USER = u1\nSIDE_TEST_KEY='/k1'\n",
                            encoding="utf-8")
        self.assertEqual(ST.ssh_base(), ["ssh", "-i", "/k1", "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                                         "u1@h1"])

    def test_the_environment_overrides_the_file(self):
        self.cfg.write_text("SIDE_TEST_HOST=from-file\nSIDE_TEST_USER=u\nSIDE_TEST_KEY=k\n", encoding="utf-8")
        os.environ["SIDE_TEST_HOST"] = "from-env"
        self.addCleanup(os.environ.pop, "SIDE_TEST_HOST", None)
        self.assertEqual(ST.ssh_base()[-1], "u@from-env")

    def test_no_file_and_no_environment_is_refused_naming_both(self):
        with self.assertRaisesRegex(ST.Refused, r"SIDE_TEST_\w+ is not set \(environment or .*side-test.env"):
            ST.ssh_base()

    def test_a_malformed_line_is_refused_by_number_never_skipped(self):
        self.cfg.write_text("SIDE_TEST_HOST=h\nnot a setting\n", encoding="utf-8")
        with self.assertRaisesRegex(ST.Refused, r"side-test.env:2: expected SIDE_TEST_<NAME>=<value>"):
            ST.config_values()

    def test_only_side_test_names_are_read(self):
        self.cfg.write_text("PATH=/evil\n", encoding="utf-8")
        with self.assertRaises(ST.Refused):
            ST.config_values()

    def test_the_default_path_follows_the_claude_config_dir(self):
        del os.environ["SIDE_TEST_CONFIG"]
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/cfg"}):
            self.assertEqual(ST.config_path(), Path("/cfg/side-test.env"))


class Requirements(FakeGit):
    """#107: with no SIDE_TEST_REQS the venv gets what CI installs for the backend suite (test-only packages too)."""
    def test_the_default_set_is_the_ci_backend_set_with_the_test_requirements(self):
        self.assertEqual(ST.DEFAULT_REQS.split(), ["requirements-ci.txt", "requirements-ci-test.txt"])
        seen = []
        os.environ.pop("SIDE_TEST_REQS", None)
        with mock.patch.object(ST, "req_hash", lambda wt, reqs: seen.append(reqs) or "h"):
            ST.run([".", "a/x_test.py", "--dry"])
        self.assertEqual(seen, [["requirements-ci.txt", "requirements-ci-test.txt"]])

    def test_the_install_uses_the_ci_index_args_and_an_override_wins(self):
        s = ST.remote_script("r", "b", "k", ["requirements-ci.txt"], ["a_test.py"], 60, "t")
        self.assertIn("pip install -q --extra-index-url https://download.pytorch.org/whl/cpu --prefer-binary", s)
        self.assertIn("pip install -q --only-binary=:all: -r", ST.remote_script("r", "b", "k", ["q.txt"], ["a"], 1,
                                                                                "t", "--only-binary=:all:"))

    def test_the_venv_key_covers_the_tracked_constraints(self):
        calls = []
        listing = "constraints/a.txt\nconstraints/b.txt"
        with mock.patch.object(ST, "git", lambda wt, *a, **k: calls.append(a) or listing):
            REAL_REQ_HASH(".", ["requirements-ci.txt"])
        self.assertIn(("show", "HEAD:constraints/b.txt"), calls)


def real_git(repo, *a):
    r = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                       capture_output=True, text=True, check=True)
    return r.stdout.strip()


class GitHistory(unittest.TestCase):
    """#102, real git: the uploaded tree gets a history in which ls-files, merge-base and diff against origin/main work,
    and its content is exactly the checked sha's."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo, self.work = Path(self.tmp.name) / "repo", Path(self.tmp.name) / "work"
        self.repo.mkdir()
        real_git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "keep.py").write_text("1\n", encoding="utf-8")
        (self.repo / "gone.py").write_text("x\n", encoding="utf-8")
        (self.repo / "same.py").write_text("same\n", encoding="utf-8")
        real_git(self.repo, "add", "-A")
        real_git(self.repo, "commit", "-q", "-m", "m0")
        self.base = real_git(self.repo, "rev-parse", "HEAD")
        real_git(self.repo, "update-ref", "refs/remotes/origin/main", self.base)
        real_git(self.repo, "checkout", "-q", "-b", "topic")
        (self.repo / "new_test.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
        (self.repo / "keep.py").write_text("2\n", encoding="utf-8")
        (self.repo / "bin.dat").write_bytes(bytes(range(256)))
        (self.repo / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        (self.repo / "run.sh").chmod(0o755)
        (self.repo / "gone.py").unlink()
        real_git(self.repo, "add", "-A")
        real_git(self.repo, "commit", "-q", "-m", "topic work")
        self.sha = real_git(self.repo, "rev-parse", "HEAD")

    def stage(self, tamper=""):
        self.work.mkdir()
        arc = subprocess.run(["git", "-C", str(self.repo), "archive", self.sha], capture_output=True, check=True)
        subprocess.run(["tar", "-x", "-C", str(self.work)], input=arc.stdout, check=True)
        patch = Path(self.tmp.name) / "patch"
        patch.write_bytes(ST.history_patch(self.repo, self.sha))
        if tamper:
            (self.work / tamper).write_text("tampered\n", encoding="utf-8")
        tree = real_git(self.repo, "rev-parse", f"{self.sha}^{{tree}}")
        return subprocess.run(["bash", "-c", "set -eu\n" + ST.git_setup_script(shlex_q(patch), tree)], cwd=self.work,
                              capture_output=True, text=True)

    def test_git_commands_work_and_see_the_branchs_own_diff(self):
        r = self.stage()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(real_git(self.work, "merge-base", "HEAD", "origin/main"),
                         real_git(self.work, "rev-parse", "origin/main"))
        self.assertEqual(sorted(real_git(self.work, "ls-files").split()),
                         ["bin.dat", "keep.py", "new_test.py", "run.sh", "same.py"])
        self.assertEqual(sorted(real_git(self.work, "diff", "--name-only", "origin/main...HEAD").split()),
                         ["bin.dat", "gone.py", "keep.py", "new_test.py", "run.sh"])
        self.assertEqual(real_git(self.work, "show", "origin/main:gone.py"), "x")      # the merge base's own tree

    def test_the_uploaded_content_is_exactly_the_checked_shas_tree(self):
        self.stage()
        self.assertEqual(real_git(self.work, "rev-parse", "HEAD^{tree}"),
                         real_git(self.repo, "rev-parse", "topic^{tree}"))

    def test_a_file_the_branch_diff_contradicts_is_refused_before_any_test(self):
        r = self.stage(tamper="keep.py")
        self.assertEqual(r.returncode, 2)
        self.assertIn("does not match the branch diff", r.stderr)

    def test_a_tree_that_differs_from_the_checked_sha_is_refused_before_any_test(self):
        r = self.stage(tamper="same.py")                 # a file the branch does not touch: only the tree id sees it
        self.assertEqual(r.returncode, 2)
        self.assertIn("the uploaded tree is not the checked sha's tree", r.stderr)

    def test_a_branch_with_no_diff_still_gets_a_history(self):
        real_git(self.repo, "checkout", "-q", "main")
        self.sha = self.base
        r = self.stage()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(real_git(self.work, "merge-base", "HEAD", "origin/main"),
                         real_git(self.work, "rev-parse", "origin/main"))
        self.assertEqual(real_git(self.work, "rev-parse", "HEAD^{tree}"),
                         real_git(self.work, "rev-parse", "origin/main^{tree}"))

    def test_the_patch_is_built_from_the_checked_sha_against_the_merge_base(self):
        seen = []
        real = subprocess.run
        with mock.patch.object(ST.subprocess, "run", lambda cmd, **k: seen.append(cmd) or real(cmd, **k)):
            ST.history_patch(self.repo, self.sha)
        diff = next(c for c in seen if "diff" in c)
        self.assertEqual(diff[-2:], [self.base, self.sha])


def shlex_q(path):
    import shlex
    return shlex.quote(str(path))


if __name__ == "__main__":
    unittest.main()
