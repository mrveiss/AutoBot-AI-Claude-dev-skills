"""stack-land scratch repo (dev-skills #200): a dirty scratch clone left by a killed build never refuses a healthy PR.
Real temp git repo, no git mocking."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, os, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("sl_scratch", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_scratch", ld))
ld.exec_module(SL)
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
FACTS = {"headRepositoryOwner": {"login": "o"}, "headRefName": "feat", "title": "t"}


class RealPC:
    def sh_rc(self, *cmd, **kw):
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=ENV)
        return p.returncode, p.stdout.strip(), p.stderr.strip()


class DirtyScratch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.g("init", "-q", "-b", "main")
        (self.d / "a.txt").write_text("a\n", encoding="utf-8")
        self.base = self.commit("base")
        self.g("checkout", "-q", "-b", "feat")
        (self.d / "new.txt").write_text("from the PR\n", encoding="utf-8")
        self.feat = self.commit("feat")
        self.g("checkout", "-q", "--detach", self.base)
        (self.d / "new.txt").write_text("leftover of a killed checkout\n", encoding="utf-8")   # untracked
        for m in (mock.patch.object(SL, "SCRATCH", self.d), mock.patch.object(SL, "pc", return_value=RealPC()),
                  mock.patch.object(SL, "pr_facts", return_value=FACTS)):
            m.start()
            self.addCleanup(m.stop)

    def g(self, *a):
        p = subprocess.run(["git", "-C", str(self.d), *a], capture_output=True, text=True, env=ENV)
        if p.returncode:
            raise AssertionError(p.stderr)
        return p.stdout.strip()

    def commit(self, msg):
        self.g("add", "-A")
        self.g("commit", "-q", "-m", msg)
        return self.g("rev-parse", "HEAD")

    def test_untracked_leftovers_do_not_refuse_a_healthy_member(self):
        steps, conflict = SL.merge_chain(self.base, [(7, self.feat)])
        self.assertIsNone(conflict)
        self.assertEqual([s["pr"] for s in steps], [7])

    def test_half_done_merge_is_aborted_too(self):
        self.g("clean", "-fdxq")
        self.g("checkout", "-q", "-b", "other", self.base)
        (self.d / "a.txt").write_text("b\n", encoding="utf-8")
        self.commit("other")
        self.g("checkout", "-q", "--detach", self.base)
        subprocess.run(["git", "-C", str(self.d), "merge", "--no-ff", "--no-commit", "other"], env=ENV)
        steps, conflict = SL.merge_chain(self.base, [(7, self.feat)])
        self.assertIsNone(conflict)

    def test_a_dirt_that_survives_the_reset_is_infra_never_a_pr_conflict(self):
        with mock.patch.object(SL, "reset_scratch"), self.assertRaises(SystemExit) as e:
            SL.merge_chain(self.base, [(7, self.feat)])
        self.assertEqual(e.exception.code, 4)

    def test_a_scratch_dir_without_its_own_git_never_cleans_the_enclosing_repo(self):
        scratch = self.d / "_scratch" / "repo"          # no .git: git would resolve to self.d, the "parent" repo
        scratch.mkdir(parents=True)
        precious = self.d / "precious-untracked.txt"
        precious.write_text("keep\n", encoding="utf-8")
        with mock.patch.object(SL, "SCRATCH", scratch), self.assertRaises(SystemExit) as e:
            SL.reset_scratch()
        self.assertEqual(e.exception.code, 4)
        self.assertTrue(precious.exists())
        self.assertTrue((self.d / "new.txt").exists())

    def test_an_invalid_dot_git_never_cleans_anything(self):
        scratch = self.d / "_scratch" / "repo"
        (scratch / ".git").mkdir(parents=True)          # a .git that is not a repository
        keep = self.d / "keep.txt"
        keep.write_text("keep\n", encoding="utf-8")
        with mock.patch.object(SL, "SCRATCH", scratch), self.assertRaises(SystemExit) as e:
            SL.reset_scratch()
        self.assertEqual(e.exception.code, 4)
        self.assertTrue(keep.exists())

    def test_an_inherited_git_dir_cannot_redirect_the_scratch_calls(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        subprocess.run(["git", "-C", other.name, "init", "-q"], env=ENV, check=True)
        (Path(other.name) / "mine.txt").write_text("not scratch\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(Path(other.name) / ".git"), "GIT_WORK_TREE": other.name}):
            SL.reset_scratch()
            self.assertNotIn("GIT_DIR", os.environ)
        self.assertTrue((Path(other.name) / "mine.txt").exists())
        self.assertFalse((self.d / "new.txt").exists())           # the scratch repo was the one cleaned


if __name__ == "__main__":
    unittest.main()
