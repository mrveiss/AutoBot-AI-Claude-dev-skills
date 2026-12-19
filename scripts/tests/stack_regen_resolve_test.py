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

    def tamper_defers(self, action):
        """A recipe that reaches the scratch repo itself (defence in depth) is refused and leaves nothing behind."""
        def tamper(recipe, sandbox, work, tmp):
            action()
            return ""
        with mock.patch.object(SL, "regen_run", side_effect=tamper):
            _, prs, _ = self.build()
        self.assertEqual([n for n, _ in prs], [1])
        self.assertEqual(run(self.scratch, "status", "--porcelain"), "")   # the aborted merge left nothing behind

    def test_recipe_editing_a_hand_written_file_defers(self):
        self.tamper_defers(lambda: (self.scratch / "schema/base.txt").write_text("tampered\n", encoding="utf-8"))

    def test_recipe_staging_a_hand_written_file_defers(self):
        def stage():
            (self.scratch / "schema/base.txt").write_text("staged\n", encoding="utf-8")
            run(self.scratch, "add", "schema/base.txt")
        self.tamper_defers(stage)

    def test_recipe_leaving_an_untracked_file_defers(self):
        self.tamper_defers(lambda: (self.scratch / "evil.sh").write_text("x", encoding="utf-8"))

    def test_recipe_moving_head_defers(self):
        self.tamper_defers(lambda: run(self.scratch, "commit", "--allow-empty", "-qm", "sneaky"))

    def test_hand_written_edit_in_the_export_is_never_copied_back(self):
        real = SL.regen_run

        def edit(recipe, sandbox, work, tmp):
            Path(work, "schema/base.txt").write_text("tampered\n", encoding="utf-8")
            return real(recipe, sandbox, work, tmp)
        with mock.patch.object(SL, "regen_run", side_effect=edit):
            steps, prs, _ = self.build()
        self.assertEqual([n for n, _ in prs], [1, 2])
        self.assertEqual(run(self.scratch, "show", f"{steps[1]['merge_sha']}:schema/base.txt"), "base")

    def test_git_calls_disable_hooks_and_fsmonitor(self):
        with mock.patch.object(SL.pc(), "sh_rc", return_value=(0, "", "")) as sh:
            SL.git("status")
        argv = sh.call_args.args
        self.assertIn("core.fsmonitor=false", argv)
        self.assertIn("core.hooksPath=/dev/null", argv)

    def test_malformed_sandbox_quoting_is_inert(self):
        with mock.patch.dict(os.environ, ENV | {"STACK_LAND_REGEN_SANDBOX": "env 'unclosed"}):
            self.assertIsNone(SL.regen_config())

    def test_plan_with_regen_configured_runs_the_recipe_and_keeps_both(self):
        with mock.patch("builtins.print"), mock.patch.object(SL, "regen_run", wraps=SL.regen_run) as ran:
            kept, conflict = SL.plan_chain(self.base, [(1, self.heads[1]), (2, self.heads[2])])
        self.assertEqual([n for n, _ in kept], [1, 2])
        self.assertIsNone(conflict)
        ran.assert_called_once()


class Escapes(Fixture):
    """A recipe (or tree) that tries to make stack-land touch the host through a symlink."""
    def outside(self):
        d = Path(self.tmp.name) / "outside"
        d.mkdir(exist_ok=True)
        (d / "types").mkdir(exist_ok=True)
        (d / "secret").write_text("host-secret\n", encoding="utf-8")
        return d

    def snapshot(self, d):
        return sorted((str(p.relative_to(d)), p.read_bytes() if p.is_file() else b"") for p in d.rglob("*"))

    def build_with_recipe(self, body):
        with mock.patch.object(SL, "regen_recipe_blob", return_value=(body.encode(), "")):
            return self.build()

    def test_symlinked_parent_in_the_stack_tree_is_refused_before_the_recipe(self):
        run(self.scratch, "checkout", "-q", "--detach", self.base)
        run(self.scratch, "rm", "-rq", "autobot-frontend")
        os.symlink(self.outside(), self.scratch / "autobot-frontend")
        run(self.scratch, "add", "-A")
        with mock.patch.object(SL, "regen_run") as ran:
            why = SL.regen_resolve([API])
        ran.assert_not_called()
        self.assertIn("tracked symlink", why)

    def test_recipe_swapping_an_export_parent_for_a_symlink_is_refused_and_writes_nothing(self):
        out = self.outside()
        before = self.snapshot(out)
        _, prs, _ = self.build_with_recipe(
            f"#!/bin/sh\nrm -rf autobot-frontend/src\nln -s {out} autobot-frontend/src\n")
        self.assertEqual([n for n, _ in prs], [1])
        self.assertEqual(self.snapshot(out), before)

    def test_file_swapped_for_a_symlink_to_a_host_file_is_refused(self):
        out = self.outside()
        _, prs, _ = self.build_with_recipe(f"#!/bin/sh\nrm -f {API}\nln -s {out}/secret {API}\n")
        self.assertEqual([n for n, _ in prs], [1])

    def test_symlink_swapped_in_between_check_and_open_is_never_followed(self):
        out = self.outside()
        work = Path(self.tmp.name) / "export"
        (work / "autobot-frontend/src/types/generated").mkdir(parents=True)
        (work / API).write_text("ok\n", encoding="utf-8")
        real = os.open

        def swap(path, flags, *a, **k):          # the hostile descendant wins the race right before the open
            if path == "src" and not (work / "autobot-frontend/src").is_symlink():
                import shutil
                shutil.rmtree(work / "autobot-frontend/src")
                os.symlink(out, work / "autobot-frontend/src")
            return real(path, flags, *a, **k)
        with mock.patch.object(SL.os, "open", side_effect=swap), self.assertRaises(OSError):
            SL.regen_read(work, API)

    def test_swapped_root_symlink_is_refused(self):
        out = self.outside()
        (out / "autobot-frontend").mkdir(exist_ok=True)
        root = Path(self.tmp.name) / "rootlink"
        os.symlink(out, root)
        with self.assertRaises(OSError):
            SL.regen_read(root, "secret")

    def test_symlinked_err_file_is_not_followed(self):
        out = self.outside()
        tmp = Path(self.tmp.name) / "errdir"
        tmp.mkdir()
        os.symlink(out / "secret", tmp / "err")
        self.assertEqual(SL.regen_err_tail(tmp), "")

    def test_control_characters_and_ansi_are_stripped_from_the_stderr_tail(self):
        tmp = Path(self.tmp.name) / "errdir2"
        tmp.mkdir()
        (tmp / "err").write_bytes(b"ok\x1b[31mred\x1b[0m\x00\x07\x7fend\tz\nline")
        self.assertEqual(SL.regen_err_tail(tmp), "okredend\tz\nline")

    def test_c1_control_characters_are_stripped_from_the_stderr_tail(self):
        tmp = Path(self.tmp.name) / "errdir3"
        tmp.mkdir()
        (tmp / "err").write_bytes("a\u009b31mb\u0085c".encode("utf-8"))
        self.assertEqual(SL.regen_err_tail(tmp), "a31mbc")

    def test_unrelated_tracked_symlink_does_not_refuse_but_a_symlinked_parent_does(self):
        run(self.scratch, "checkout", "-q", "--detach", self.base)
        os.symlink("elsewhere", self.scratch / "autobot-frontend/unrelated-link")
        run(self.scratch, "add", "-A")
        self.assertEqual(SL.regen_symlinked([API]), "")
        run(self.scratch, "rm", "-rqf", "autobot-frontend/src")
        os.symlink("elsewhere", self.scratch / "autobot-frontend/src")
        run(self.scratch, "add", "-A")
        self.assertEqual(SL.regen_symlinked([API]), "autobot-frontend/src")

    def test_index_only_write_gives_exactly_the_expected_blob_and_mode(self):
        steps, prs, _ = self.build()
        self.assertEqual([n for n, _ in prs], [1, 2])
        row = run(self.scratch, "ls-tree", steps[1]["merge_sha"], API)
        mode, _, rest = row.partition(" ")
        sha = rest.split()[1]
        self.assertEqual(mode, "100644")
        self.assertEqual(run(self.scratch, "rev-parse", f"{steps[1]['merge_sha']}:{API}"), sha)
        want = subprocess.run(["git", "hash-object", "--stdin"], input=b"base\nline1\nline2\n",
                              capture_output=True, check=True).stdout.decode().strip()
        self.assertEqual(sha, want)
        self.assertEqual(run(self.scratch, "status", "--porcelain"), "")    # worktree synced from HEAD after commit


class ModeOnly(Fixture):
    recipe = f"#!/bin/sh\ncat schema/*.txt | sort > {API}\nchmod +x {API}\n"

    def test_a_mode_change_is_not_copied_back(self):
        steps, prs, _ = self.build()
        self.assertEqual([n for n, _ in prs], [1, 2])
        row = run(self.scratch, "ls-tree", steps[1]["merge_sha"], API)
        self.assertTrue(row.startswith("100644 "), row)


class Hangs(Fixture):
    recipe = "#!/bin/sh\nsleep 300 &\nsleep 300\n"

    def test_a_hanging_recipe_is_killed_with_its_children_and_defers(self):
        with mock.patch.object(SL, "REGEN_TIMEOUT", 1.0):
            _, prs, _ = self.build()
        self.assertEqual([n for n, _ in prs], [1])


class LeavesGrandchild(Fixture):
    recipe = f"#!/bin/sh\ncat schema/*.txt | sort > {API}\n(sleep 300 >/dev/null 2>&1 &)\n"

    def test_a_grandchild_holding_the_output_does_not_hang_the_build(self):
        with mock.patch.object(SL, "REGEN_TIMEOUT", 30.0):
            _, prs, _ = self.build()
        self.assertEqual([n for n, _ in prs], [1, 2])


class SymlinkRecipe(Fixture):
    def relink(self, link_dir):
        work = Path(self.tmp.name) / "work"
        run(work, "checkout", "-q", "main")
        if link_dir:
            run(work, "mv", "tools", "real_tools")
            os.symlink("real_tools", work / "tools")
        else:
            run(work, "rm", "-q", RECIPE)
            (work / "tools").mkdir(exist_ok=True)
            os.symlink("../schema/base.txt", work / RECIPE)
        run(work, "add", "-A"), run(work, "commit", "-qm", "link"), run(work, "push", "-q", "origin", "main")
        run(self.scratch, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")

    def test_symlink_recipe_path_defers(self):
        self.relink(False)
        _, prs, _ = self.build()
        self.assertEqual([n for n, _ in prs], [1])

    def test_symlinked_directory_component_defers(self):
        self.relink(True)
        _, prs, _ = self.build()
        self.assertEqual([n for n, _ in prs], [1])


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

        def off_by_one(recipe, sandbox, work, tmp):
            why = real(recipe, sandbox, work, tmp)
            with open(Path(work) / API, "a", encoding="utf-8") as fh:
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
