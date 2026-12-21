"""#193: the scratch repo is self-contained, so a prune in the source checkout cannot break its fetches. Real git."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, os, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_dis_t", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_dis_t", loader))
loader.exec_module(SL)
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


def run(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, env=ENV, capture_output=True, text=True, encoding="utf-8")


class PC:
    def sh_rc(self, *a, timeout=None):
        r = subprocess.run(a, env=ENV, capture_output=True, text=True, encoding="utf-8")
        return r.returncode, r.stdout, r.stderr


class Dissociate(unittest.TestCase):
    def test_a_prune_in_the_source_checkout_no_longer_breaks_the_scratch_repo(self):
        with tempfile.TemporaryDirectory() as d:
            src, scratch = Path(d) / "src", Path(d) / "scratch"
            run("init", "-q", str(src))
            (src / "a").write_text("1", encoding="utf-8")
            run("add", "a", cwd=src)
            run("commit", "-q", "-m", "one", cwd=src)
            run("clone", "-q", "--reference", str(src), str(src), str(scratch))     # the legacy borrowed layout
            self.assertTrue((scratch / ".git/objects/info/alternates").exists())
            (src / "b").write_text("2", encoding="utf-8")
            run("add", "b", cwd=src)
            run("commit", "-q", "-m", "two", cwd=src)
            run("fetch", "-q", str(src), "+HEAD:refs/stack-pr/1", cwd=scratch)
            run("update-ref", "-d", "refs/heads/master", cwd=src)
            run("update-ref", "-d", "refs/heads/main", cwd=src)
            with mock.patch.object(SL, "SCRATCH", scratch), mock.patch.object(SL, "_PC", [PC()]):
                SL.dissociate_scratch()
            self.assertFalse((scratch / ".git/objects/info/alternates").exists())
            run("reflog", "expire", "--expire=now", "--all", cwd=src)
            self.assertEqual(run("prune", "--expire=now", cwd=src).returncode, 0)
            self.assertEqual(run("fsck", "--no-dangling", cwd=scratch).returncode, 0)
            self.assertEqual(run("rev-parse", "--verify", "refs/stack-pr/1^{commit}", cwd=scratch).returncode, 0)

    def test_a_repack_that_finds_a_pruned_object_deletes_the_scratch_repo_to_be_recloned(self):
        class Missing:
            def sh_rc(self, *a, timeout=None):
                return 128, "", "fatal: unable to read 1234abcd"
        with tempfile.TemporaryDirectory() as d:
            scratch = Path(d) / "scratch"
            (scratch / ".git/objects/info").mkdir(parents=True)
            (scratch / ".git/objects/info/alternates").write_text("/gone", encoding="utf-8")
            with mock.patch.object(SL, "SCRATCH", scratch), mock.patch.object(SL, "_PC", [Missing()]), \
                    mock.patch("builtins.print"):
                SL.dissociate_scratch()
            self.assertFalse(scratch.exists())

    def test_ensure_scratch_reclones_under_the_same_lock_that_deleted_the_repo(self):
        events = []

        class Seq:
            def sh_rc(self, *a, timeout=None):
                events.append(a[1] if a[0] != "git" else a[3] if a[1] == "-C" else a[1])
                return (128, "", "fatal: unable to read 1234") if "repack" in a else (0, "", "")

            def sh(self, *a, timeout=None):
                return "url"
        with tempfile.TemporaryDirectory() as d:
            scratch = Path(d) / "repo"
            (scratch / ".git/objects/info").mkdir(parents=True)
            (scratch / ".git/objects/info/alternates").write_text("/gone", encoding="utf-8")
            held = []
            real = SL.scratch_lock

            def lock():
                lk = real()
                held.append(True)
                return lk
            with mock.patch.object(SL, "SCRATCH", scratch), mock.patch.object(SL, "_PC", [Seq()]), \
                    mock.patch.object(SL, "scratch_lock", lock), mock.patch.object(SL, "git"), \
                    mock.patch.object(SL, "clone_scratch", side_effect=lambda: events.append("clone")), \
                    mock.patch("builtins.print"):
                SL.ensure_scratch()
            self.assertEqual(held, [True])                 # ONE lock covers the delete and the clone
            self.assertIn("clone", events)
            self.assertFalse(scratch.exists())

    def test_a_repo_without_alternates_is_left_alone(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(SL, "SCRATCH", Path(d) / "s"):
            SL.dissociate_scratch()


if __name__ == "__main__":
    unittest.main()
