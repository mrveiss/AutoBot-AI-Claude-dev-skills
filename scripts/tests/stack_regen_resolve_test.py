"""stack-land #180: a generated-file-only conflict is resolved by regenerating (recipe from the TARGET repo's
origin/main, behind a sandbox prefix, both opt-in), proven at land time against the tree the stack tested.
Real git on temp repos; the recipe is a stub script this test writes: no project code runs."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, os, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_regen", "stack-land")
API = "autobot-frontend/src/types/generated/api.ts"
RECIPE = "tools/regen.sh"
GOOD = f"#!/bin/sh\ncat schema/*.txt | sort > {API}\n"
ENV = {"STACK_LAND_REGEN_RECIPE": RECIPE, "STACK_LAND_REGEN_SANDBOX": "env"}


def run(cwd, *a):
    r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(cwd), *a],
                       capture_output=True, text=True, encoding="utf-8", check=True)
    return r.stdout.strip()


def put(repo, rel, text, mode=None):
    p = Path(repo) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    if mode:
        p.chmod(mode)


class Fixture(unittest.TestCase):
    """origin (bare) with main = base + the recipe; PR 1 and PR 2 each add a schema line and edit api.ts in one hunk."""
    recipe, recipe_mode = GOOD, 0o755

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.origin, work, self.scratch = t / "origin.git", t / "work", t / "scratch"
        run(t, "init", "-q", "--bare", "-b", "main", str(self.origin))
        run(t, "clone", "-q", str(self.origin), str(work))
        put(work, "schema/base.txt", "base\n")
        put(work, API, "base\n")
        put(work, RECIPE, self.recipe, self.recipe_mode)
        run(work, "add", "-A"), run(work, "commit", "-qm", "base"), run(work, "push", "-q", "origin", "HEAD:main")
        self.base = run(work, "rev-parse", "HEAD")
        self.heads = {n: self.branch(work, n) for n in (1, 2)}
        run(t, "clone", "-q", str(self.origin), str(self.scratch))
        patches = [mock.patch.object(SL, "SCRATCH", self.scratch),
                   mock.patch.dict(os.environ, ENV),
                   mock.patch.object(SL, "pr_facts", side_effect=lambda n: {
                       "headRepositoryOwner": {"login": "o"}, "headRefName": f"pr{n}", "title": f"t{n}",
                       "isCrossRepository": False})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def branch(self, work, n):
        run(work, "checkout", "-q", "-b", f"pr{n}", self.base)
        put(work, f"schema/{n}.txt", f"line{n}\n")
        put(work, API, f"base\nline{n}\n")
        run(work, "add", "-A"), run(work, "commit", "-qm", f"pr{n}")
        run(work, "push", "-q", "origin", f"pr{n}:pr{n}")
        sha = run(work, "rev-parse", "HEAD")
        run(self.origin, "update-ref", f"refs/pull/{n}/head", sha)
        return sha

    def build(self):
        with mock.patch("builtins.print") as pr:
            steps, prs = SL.merge_dropping_conflicts(self.base, [(1, self.heads[1]), (2, self.heads[2])])
        return steps, prs, [str(c.args[0]) for c in pr.call_args_list]

    def api_at(self, sha):
        return run(self.scratch, "show", f"{sha}:{API}")


class Build(Fixture):
    def test_two_members_overlapping_in_api_ts_land_in_one_stack(self):        # AC1
        steps, prs, out = self.build()
        self.assertEqual([n for n, _ in prs], [1, 2])
        self.assertEqual([s["pr"] for s in steps], [1, 2])
        self.assertEqual(steps[1]["regen"], [API])
        self.assertNotIn("regen", steps[0])
        self.assertEqual(self.api_at(steps[1]["merge_sha"]), "base\nline1\nline2")
        self.assertEqual(out, [])
        self.assertEqual(run(self.scratch, "rev-parse", f"{steps[1]['merge_sha']}^{{tree}}"), steps[1]["tree"])

    def test_unconfigured_keeps_the_defer(self):                                # AC: no default
        for env in ({"STACK_LAND_REGEN_RECIPE": ""}, {"STACK_LAND_REGEN_SANDBOX": ""}):
            with mock.patch.dict(os.environ, ENV | env):
                _, prs, out = self.build()
            self.assertEqual([n for n, _ in prs], [1])
            self.assertEqual(out, [f"DEFERRED #2: shares generated {API} with #1; next stack after regen"])

    def test_recipe_path_must_be_repo_relative(self):
        for bad in ("/etc/x", "../x", "a/../../x"):
            with mock.patch.dict(os.environ, ENV | {"STACK_LAND_REGEN_RECIPE": bad}):
                self.assertIsNone(SL.regen_config())

    def test_non_generated_conflict_is_dropped_as_before_and_never_regenerated(self):    # AC4
        work = Path(self.tmp.name) / "work"
        for n in (1, 2):
            run(work, "checkout", "-q", f"pr{n}")
            put(work, "autobot-backend/x.py", f"v{n}\n")
            run(work, "add", "-A"), run(work, "commit", "-qm", f"x{n}")
            run(work, "push", "-q", "origin", f"pr{n}:pr{n}")
            self.heads[n] = run(work, "rev-parse", "HEAD")
            run(self.origin, "update-ref", f"refs/pull/{n}/head", self.heads[n])
        run(self.scratch, "fetch", "-q", "origin", "+refs/pull/*/head:refs/stack-pr/*")
        with mock.patch.object(SL, "regen_run") as ran:
            steps, prs, out = self.build()
        ran.assert_not_called()
        self.assertEqual([n for n, _ in prs], [1])
        self.assertTrue(out[0].startswith("DROPPED #2: conflicts with another stack member"))

    def test_regen_failure_defers(self):
        with mock.patch.object(SL, "regen_run", return_value="regen recipe exited 1: boom"):
            _, prs, out = self.build()
        self.assertEqual([n for n, _ in prs], [1])
        self.assertEqual(out, [f"DEFERRED #2: shares generated {API} with #1; next stack after regen"])

    def test_regen_touching_a_hand_written_file_defers(self):
        def stray(recipe, sandbox):
            (self.scratch / "schema/base.txt").write_text("tampered\n", encoding="utf-8")
            return ""
        with mock.patch.object(SL, "regen_run", side_effect=stray):
            _, prs, _ = self.build()
        self.assertEqual([n for n, _ in prs], [1])
        self.assertEqual(run(self.scratch, "status", "--porcelain"), "")   # the aborted merge left nothing behind


class NotExecutable(Fixture):
    recipe_mode = 0o644

    def test_recipe_without_the_exec_bit_on_main_defers(self):
        _, prs, _ = self.build()
        self.assertEqual([n for n, _ in prs], [1])


class FailingRecipe(Fixture):
    recipe = "#!/bin/sh\nexit 3\n"

    def test_recipe_exit_code_defers(self):
        _, prs, out = self.build()
        self.assertEqual([n for n, _ in prs], [1])
        self.assertEqual(len(out), 1)


class Land(Fixture):
    def staged(self):
        """The stack built, member 1 on origin main (its recorded merge), member 2 pending with its step."""
        steps, _, _ = self.build()
        run(self.scratch, "push", "-q", "origin", f"{steps[0]['merge_sha']}:refs/heads/main")
        return steps[0]["merge_sha"], dict(steps[1])

    def branch_head(self, n):
        return run(self.origin, "rev-parse", f"refs/heads/pr{n}")

    def sync(self, s, expected, moved=None):
        pcm = mock.Mock()
        pcm.review_ok.return_value = True
        with mock.patch.object(SL.pc(), "_carry_after_sync", pcm._carry_after_sync), \
                mock.patch.object(SL.pc(), "review_ok", pcm.review_ok), \
                mock.patch.object(SL, "wait_for_synced_head", side_effect=lambda n, h: moved or self.branch_head(n)):
            return SL.regen_sync_head(s, expected), pcm

    def test_equal_tree_pushes_the_sync_commit_and_carries_the_approve(self):  # AC1 land side
        expected, s = self.staged()
        (new, why), pcm = self.sync(s, expected)
        self.assertEqual(why, "")
        self.assertEqual(new, self.branch_head(2))
        self.assertEqual(run(self.scratch, "rev-parse", f"{new}^{{tree}}"), s["tree"])
        pcm._carry_after_sync.assert_called_once_with(2, self.heads[2])
        pcm.review_ok.assert_called_once_with(2, {"headRefOid": new})

    def test_regen_differing_by_one_byte_is_refused_and_pushes_nothing(self):  # AC2
        expected, s = self.staged()
        real = SL.regen_run

        def off_by_one(recipe, sandbox):
            why = real(recipe, sandbox)
            with open(self.scratch / API, "a", encoding="utf-8") as fh:
                fh.write("x")
            return why
        with mock.patch.object(SL, "regen_run", side_effect=off_by_one):
            (new, why), pcm = self.sync(s, expected)
        self.assertEqual(new, "")
        self.assertIn("!= tested tree", why)
        self.assertEqual(self.branch_head(2), self.heads[2])
        pcm._carry_after_sync.assert_not_called()
        pcm.review_ok.assert_not_called()

    def test_failed_regen_at_land_time_refuses(self):
        expected, s = self.staged()
        with mock.patch.object(SL, "regen_run", return_value="regen recipe exited 1: x"):
            (new, why), pcm = self.sync(s, expected)
        self.assertEqual(new, "")
        self.assertEqual(self.branch_head(2), self.heads[2])

    def test_head_that_never_reports_the_pushed_commit_refuses(self):
        expected, s = self.staged()
        (new, why), pcm = self.sync(s, expected, moved="deadbeef")
        self.assertEqual(new, "")
        self.assertIn("did not move", why)
        pcm.review_ok.assert_not_called()

    def test_fork_head_is_refused(self):
        expected, s = self.staged()
        with mock.patch.object(SL, "pr_facts", return_value={"isCrossRepository": True, "headRefName": "pr2"}):
            (new, why), _ = self.sync(s, expected)
        self.assertIn("fork head", why)


class LandOne(unittest.TestCase):
    def run_one(self, s, sync):
        st = {"id": "regen-fixture", "base": "b0", "expected_main": "m0", "landed": [], "prs": [s]}
        with mock.patch.object(SL, "merge_refusal", return_value=""), mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "regen_sync_head", side_effect=sync) as rs, \
                mock.patch.object(SL, "merge_pr", return_value=None) as mp, \
                mock.patch.object(SL, "merged_checks", return_value=None), mock.patch.object(SL, "say"), \
                mock.patch.object(SL, "mark_landing_untested", return_value=False):
            return SL.land_one(st, s), rs, mp

    def test_sync_refusal_stops_the_member_before_any_merge(self):
        s = {"pr": 7, "head": "h1", "tree": "t", "regen": ["x"]}
        why, _, mp = self.run_one(s, lambda s, e: ("", "tree differs"))
        self.assertEqual(why, "#7 refused by gate regen-sync: tree differs")
        mp.assert_not_called()

    def test_synced_head_is_the_one_merged_and_is_recorded(self):
        s = {"pr": 7, "head": "h1", "tree": "t", "regen": ["x"]}
        why, _, mp = self.run_one(s, lambda s, e: ("h2", ""))
        self.assertFalse(why)
        mp.assert_called_once_with(7, "h2")
        self.assertTrue(s["regen_synced"])

    def test_unflagged_member_is_untouched(self):
        why, rs, mp = self.run_one({"pr": 7, "head": "h1", "tree": "t"}, lambda s, e: ("", "never"))
        rs.assert_not_called()
        mp.assert_called_once_with(7, "h1")


if __name__ == "__main__":
    unittest.main()
