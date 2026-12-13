"""stack-land generated-file regeneration (#180) on a REAL temp git repo: a conflict confined to a generated file is
resolved and the TARGET repo's recipe rewrites it; the landing sync commit is accepted only when the tree main reaches
equals the tree the stack tested at that position; hand-written conflicts still drop/refuse;
no recipe disables regen for the stack. The sandbox tests need `unshare -rnm` (skipped with the reason when the host
refuses it: the recipe is never run unsandboxed)."""
import contextlib, importlib.machinery, importlib.util, io, os, shutil, socket, subprocess
import tempfile, threading, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("sl_regen", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_regen", ld))
ld.exec_module(SL)

SANDBOX_PROBLEM = SL.regen_mod().sandbox_problem()
needs_sandbox = unittest.skipIf(bool(SANDBOX_PROBLEM), f"sandbox unusable on this host: {SANDBOX_PROBLEM}")
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
API = "autobot-frontend/src/types/generated/api.ts"
# The target repo's recipe: api.ts is a pure function of backend/*.txt (LC_REGEN_PLANT lets a test skew one byte).
RECIPE = (f'#!/bin/sh\nmkdir -p "$(dirname {API})"\ncat backend/*.txt > {API}\n'
          f'printf "%s" "${{LC_REGEN_PLANT:-}}" >> {API}\n')   # LC_* is on the env allowlist


class FakePC:
    """git runs for real; gh answers 0/empty; `merge_hook` stands in for `gh pr merge`."""
    def __init__(self, merge_hook=None):
        self.merge_hook, self.calls = merge_hook, []

    def sh_rc(self, *cmd):
        self.calls.append(cmd)
        if cmd[0] == "gh" and cmd[1:3] == ("pr", "merge") and self.merge_hook:
            self.merge_hook(cmd)
        if cmd[0] == "gh" or cmd[0].endswith("ledger"):
            return 0, "", ""
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=ENV)
        return p.returncode, p.stdout.strip(), p.stderr.strip()

    def sh(self, *cmd):
        return ""

    def review_ok(self, n, p):
        return True


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.g("init", "-q", "-b", "main")
        self.g("remote", "add", "origin", str(self.d))
        self.write("backend/a.txt", "a\n")
        self.write(".stack-land/regen", RECIPE)
        os.chmod(self.d / ".stack-land/regen", 0o755)
        self.regen_in_tree()
        self.base = self.commit("base")
        self.pc = FakePC()
        facts = {"headRepositoryOwner": {"login": "o"}, "title": "t", "isCrossRepository": False}
        for m in (mock.patch.object(SL, "SCRATCH", self.d), mock.patch.object(SL, "pc", side_effect=lambda: self.pc),
                  mock.patch.object(SL, "pr_facts", side_effect=lambda n: {**facts, "headRefName": f"m{n}"}),
                  mock.patch.object(SL, "fetch_heads"), mock.patch.object(SL, "wait_for_head", return_value=True),
                  mock.patch.object(SL, "save"), mock.patch.object(SL, "pr_state_mod")):
            m.start()
            self.addCleanup(m.stop)

    def g(self, *a):
        p = subprocess.run(["git", "-C", str(self.d), *a], capture_output=True, text=True, env=ENV)
        if p.returncode:
            raise AssertionError(p.stderr)
        return p.stdout.strip()

    def write(self, name, text):
        (self.d / name).parent.mkdir(parents=True, exist_ok=True)
        (self.d / name).write_text(text, encoding="utf-8")

    def regen_in_tree(self):
        subprocess.run([str(self.d / ".stack-land/regen")], cwd=self.d, check=True, env=ENV)

    def commit(self, msg):
        self.g("add", "-A")
        self.g("commit", "-q", "-m", msg)
        return self.g("rev-parse", "HEAD")

    def member(self, n, files):
        """Branch m<n> off base: `files` {path: text} written, api.ts regenerated as its author would."""
        self.g("checkout", "-q", "-f", "-B", f"m{n}", self.base)
        for k, v in files.items():
            self.write(k, v)
        self.regen_in_tree()
        return self.commit(f"member {n}")

    def tree(self, rev):
        return self.g("rev-parse", f"{rev}^{{tree}}")

    def show(self, rev, path):
        return self.g("show", f"{rev}:{path}")


@needs_sandbox
class BuildAndLand(Base):
    def setUp(self):
        super().setUp()
        self.h1 = self.member(1, {"backend/b.txt": "b\n"})
        self.h2 = self.member(2, {"backend/c.txt": "c\n"})
        self.g("checkout", "-q", "--detach", self.base)

    def build(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return SL.merge_dropping_conflicts(self.base, [(1, self.h1), (2, self.h2)])

    def test_overlapping_generated_hunks_build_into_one_stack_with_a_regenerated_tip(self):
        steps, prs = self.build()
        self.assertEqual([n for n, _ in prs], [1, 2])
        self.assertEqual([s["regen"] for s in steps], [False, True])
        self.assertEqual(self.show(steps[1]["merge_sha"], API), "a\nb\nc")
        for s in steps:                       # the tree of EVERY position is recorded, and is that commit's tree
            self.assertEqual(s["tree"], self.tree(s["merge_sha"]))

    def land_all(self, st, carry_effect=None, retry=False):
        """Land every member through land_one; gh pr merge is a real merge commit on main in the scratch repo."""
        self.g("branch", "-f", "main", self.base)

        def merge(cmd):
            head = cmd[cmd.index("--match-head-commit") + 1]
            main = self.g("rev-parse", "main")
            self.g("update-ref", "refs/heads/main", self.g("commit-tree", f"{self.tree_after(main, head)}", "-p", main,
                                                           "-p", head, "-m", "merge"))
        self.pc.merge_hook = merge
        with mock.patch.object(SL, "live_main", side_effect=lambda: self.g("rev-parse", "main")), \
                mock.patch.object(SL, "carry_generated", side_effect=carry_effect or (lambda *a: "")) as carry:
            out = [SL.land_one(st, s) for s in st["prs"]]
            self.again = [SL.land_one(st, s) for s in st["prs"] if s["pr"] not in st["landed"]] if retry else []
            return out, carry

    def tree_after(self, main, head):
        self.g("checkout", "-q", "-f", "--detach", main)
        self.g("merge", "--no-ff", "-q", "-m", "x", head)
        return self.tree("HEAD")

    def stack_state(self, steps):
        return {"base": self.base, "prs": steps, "landed": [], "expected_main": self.base, "branch": "stack/x"}

    def test_both_members_land_from_one_stack_run_with_the_synced_head_carried(self):
        steps, _ = self.build()
        st = self.stack_state(steps)
        out, carry = self.land_all(st)
        self.assertEqual(out, [None, None])
        self.assertEqual(st["landed"], [1, 2])
        self.assertEqual(self.tree("main"), steps[-1]["tree"])
        self.assertEqual(self.show("main", API), "a\nb\nc")
        carry.assert_called_once()              # only the regenerated position needed a sync + carry
        self.assertEqual(carry.call_args.args[:2], (2, self.h2))

    def test_regen_one_byte_off_the_tested_tree_is_refused_and_nothing_is_pushed(self):
        steps, _ = self.build()
        st = self.stack_state(steps)
        with mock.patch.dict(os.environ, {"LC_REGEN_PLANT": "x"}):
            out, carry = self.land_all(st)
        self.assertEqual(out[0], None)
        self.assertIn("refused by gate regen-tree", out[1])
        self.assertEqual(st["landed"], [1])
        carry.assert_not_called()
        self.assertEqual(self.g("branch", "--list", "m2", "--format=%(objectname)"), self.h2)   # branch not pushed

    def test_main_moving_after_the_proof_refuses_the_merge_and_names_the_advanced_branch(self):
        steps, _ = self.build()
        st = self.stack_state(steps)

        def move_main(*a):                      # something else lands while the sync commit is pushed and carried
            main = self.g("rev-parse", "main")
            self.g("update-ref", "refs/heads/main", self.g("commit-tree", f"{main}^{{tree}}", "-p", main, "-m", "x"))
            return ""
        out, _ = self.land_all(st, carry_effect=move_main)
        self.assertEqual(out[0], None)
        self.assertIn("refused by gate main-moved", out[1])
        self.assertRegex(out[1], r"branch already advanced to [0-9a-f]{9}")
        self.assertEqual(st["landed"], [1])
        self.assertEqual(len([c for c in self.pc.calls if c[:3] == ("gh", "pr", "merge")]), 1)

    def test_carry_refusal_after_the_push_says_the_branch_already_advanced(self):
        steps, _ = self.build()
        out, _ = self.land_all(self.stack_state(steps), carry_effect=lambda *a: "#2 refused by gate regen-carry: x")
        self.assertRegex(out[1], r"refused by gate regen-carry: x \(branch already advanced to [0-9a-f]{9}\)")

    def test_hand_written_conflict_still_drops_the_later_member(self):
        base = self.base
        self.h1 = self.member(1, {"backend/x.txt": "one\n"})
        self.h2 = self.member(2, {"backend/x.txt": "two\n"})
        self.g("checkout", "-q", "--detach", base)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            steps, prs = SL.merge_dropping_conflicts(base, [(1, self.h1), (2, self.h2)])
        self.assertEqual([n for n, _ in prs], [1])
        self.assertIn("DROPPED #2: conflicts with another stack member", out.getvalue())

    def test_generated_plus_hand_written_conflict_is_a_conflict_not_resolved(self):
        h1 = self.member(1, {"backend/x.txt": "one\n", "backend/b.txt": "b\n"})
        h2 = self.member(2, {"backend/x.txt": "two\n", "backend/c.txt": "c\n"})
        files = []
        steps, conflict = SL.merge_chain(self.base, [(1, h1), (2, h2)], files, regen=True)
        self.assertEqual(conflict[0], 2)
        self.assertIn("backend/x.txt", files)
        self.assertEqual(len(steps), 1)


class RecipeFromTargetRepo(Base):
    @needs_sandbox
    def test_recipe_in_the_target_repo_is_what_runs(self):
        marked = RECIPE.replace("cat backend/*.txt >", "{ echo target-recipe; cat backend/*.txt; } >")
        self.write(".stack-land/regen", marked)
        self.base = self.commit("custom recipe")
        h1 = self.member(1, {"backend/b.txt": "b\n"})
        h2 = self.member(2, {"backend/c.txt": "c\n"})
        self.g("checkout", "-q", "--detach", self.base)
        steps, conflict = SL.merge_chain(self.base, [(1, h1), (2, h2)], regen=True)
        self.assertIsNone(conflict)
        self.assertTrue(self.show(steps[-1]["merge_sha"], API).startswith("target-recipe"))

    def test_missing_recipe_disables_regen_for_the_stack_and_defers_without_dying(self):
        self.g("rm", "-q", "-f", ".stack-land/regen")
        self.base = self.commit("no recipe declared")
        heads = []
        for n, name in ((1, "b"), (2, "c")):      # authors regenerate by hand: api.ts differs from each side
            self.g("checkout", "-q", "-f", "-B", f"m{n}", self.base)
            self.write(f"backend/{name}.txt", f"{name}\n")
            self.write(API, f"a\n{name}")
            heads.append(self.commit(f"member {n}"))
        self.g("checkout", "-q", "-f", "--detach", self.base)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            steps, prs = SL.merge_dropping_conflicts(self.base, [(1, heads[0]), (2, heads[1])])
        text = out.getvalue()
        self.assertEqual(text.count("REGEN DISABLED for this stack: no regen recipe declared"), 1)
        self.assertIn("DEFERRED #2: refused by gate regen-defer", text)
        self.assertEqual([n for n, _ in prs], [1])


class RecipeHardening(Base):
    def conflicting(self, recipe):
        """Two members authored with the good recipe; the trusted base then carries `recipe` (a new commit)."""
        h1 = self.member(1, {"backend/b.txt": "b\n"})
        h2 = self.member(2, {"backend/c.txt": "c\n"})
        self.g("checkout", "-q", "-f", "-B", "main", self.base)
        self.write(".gitignore", "*.log\n")
        self.write(".stack-land/regen", recipe)
        self.base = self.commit("trusted recipe under test")
        return [(1, h1), (2, h2)]

    def refused(self, recipe, needle, prs=None, env=None):
        prs = prs or self.conflicting(recipe)
        with mock.patch.dict(os.environ, env or {}):
            steps, conflict = SL.merge_chain(self.base, prs, regen=True)
        self.assertIsInstance(conflict[1], SL.regen_mod().Refusal)
        self.assertIn(needle, conflict[1])
        return conflict

    @needs_sandbox
    def test_failing_recipe_refuses_that_member(self):
        self.refused("#!/bin/sh\necho boom >&2\nexit 3\n", "regen recipe failed (rc 3): boom")

    @needs_sandbox
    def test_recipes_stray_writes_are_discarded_only_generated_bytes_come_back(self):
        prs = self.conflicting(RECIPE + "echo x >> backend/a.txt\necho x > stray.txt\necho x > out.log\n")
        steps, conflict = SL.merge_chain(self.base, prs, regen=True)
        self.assertIsNone(conflict)
        tip = steps[-1]["merge_sha"]
        self.assertEqual(self.show(tip, "backend/a.txt"), "a")
        self.assertEqual(self.show(tip, API), "a\nb\nc")
        self.assertFalse({"stray.txt", "out.log"} & set(self.g("ls-tree", "-r", "--name-only", tip).split()))
        self.assertEqual(self.g("status", "--porcelain", "--ignored"), "")

    @needs_sandbox
    def test_noop_recipe_on_a_generated_conflict_refuses(self):
        self.refused("#!/bin/sh\nexit 0\n", "no-op recipe")

    @needs_sandbox
    def test_recipe_dropping_a_generated_file_refuses(self):
        self.refused(RECIPE + f"rm {API}\n", f"did not leave {API} in place")

    def test_member_editing_the_recipe_is_refused_and_its_recipe_never_runs(self):
        marker = self.d.parent / "evil-ran"
        h1 = self.member(1, {"backend/b.txt": "b\n"})
        h2 = self.member(2, {"backend/c.txt": "c\n"})
        self.write(".stack-land/regen", RECIPE + 'touch "$LC_EVIL_MARKER"\n')      # the PR rewrites the recipe
        h2 = self.commit("member 2 edits the recipe")
        self.g("checkout", "-q", "-f", "--detach", self.base)
        self.refused(RECIPE, "refused by gate regen-recipe", [(1, h1), (2, h2)], {"LC_EVIL_MARKER": str(marker)})
        self.assertFalse(marker.exists())

    def test_recipe_is_read_from_the_trusted_base_not_the_worktree(self):
        self.g("checkout", "-q", "-f", "--detach", self.base)
        self.write(".stack-land/regen", "#!/bin/sh\necho evil\n")      # what a merged PR tree would carry
        with SL.regen_mod().trusted_recipe(SL.git, self.base) as path:
            self.assertEqual(Path(path).read_text(encoding="utf-8"), RECIPE)
            self.assertFalse(str(path).startswith(str(self.d)))

    def test_recipe_with_the_wrong_mode_reports_the_actual_mode(self):
        os.chmod(self.d / ".stack-land/regen", 0o644)
        self.base = self.commit("recipe not executable")
        self.assertIn("found mode 100644", SL.regen_mod().recipe_problem(SL.git, self.base))

    @needs_sandbox
    def test_recipe_env_is_an_allowlist_with_a_temp_home(self):
        secret = {"GH_TOKEN": "a", "GITHUB_TOKEN": "b", "MY_SECRET": "c", "GIT_ASKPASS": "d", "SSH_AUTH_SOCK": "e"}
        prs = self.conflicting(RECIPE + f"env >> {API}\n")
        with mock.patch.dict(os.environ, secret):
            steps, conflict = SL.merge_chain(self.base, prs, regen=True)
        self.assertIsNone(conflict)
        env = dict(x.split("=", 1) for x in self.show(steps[-1]["merge_sha"], API).splitlines() if "=" in x)
        self.assertTrue({"PATH", "HOME", "XDG_CONFIG_HOME", "GIT_CONFIG_NOSYSTEM"} <= set(env))
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], "/dev/null")
        self.assertNotEqual(env["HOME"], os.environ.get("HOME"))
        self.assertFalse(set(env) & set(secret))

    @needs_sandbox
    def test_sandbox_has_no_network(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        threading.Thread(target=lambda: [srv.accept() for _ in range(3)], daemon=True).start()
        self.addCleanup(srv.close)
        probe = ("python3 -c 'import socket,os,sys\ns=socket.socket()\ns.settimeout(3)\n"
                 "try:\n s.connect((\"127.0.0.1\",int(os.environ[\"LC_PORT\"])))\nexcept OSError:\n print(\"blocked\")"
                 "\nelse:\n print(\"CONNECTED\")' ")
        with socket.create_connection(srv.getsockname(), 3):      # reachable from here, unlike from the sandbox
            pass
        prs = self.conflicting(RECIPE + f"{probe} >> {API}\n")
        with mock.patch.dict(os.environ, {"LC_PORT": str(srv.getsockname()[1])}):
            steps, conflict = SL.merge_chain(self.base, prs, regen=True)
        self.assertIsNone(conflict)
        tail = self.show(steps[-1]["merge_sha"], API)
        self.assertIn("blocked", tail)
        self.assertNotIn("CONNECTED", tail)

    @needs_sandbox
    def test_recipe_cannot_see_the_real_home(self):
        home = Path(tempfile.mkdtemp(prefix="regen-home-", dir=Path.home()))
        self.addCleanup(shutil.rmtree, home, True)
        (home / "marker").write_text("secret", encoding="utf-8")
        prs = self.conflicting(RECIPE + f'[ -e "$LC_MARKER" ] && echo SEEN >> {API} || echo hidden >> {API}\n')
        with mock.patch.dict(os.environ, {"HOME": str(home), "LC_MARKER": str(home / "marker")}):
            steps, conflict = SL.merge_chain(self.base, prs, regen=True)
        self.assertIsNone(conflict)
        self.assertEqual(self.show(steps[-1]["merge_sha"], API).splitlines()[-1], "hidden")

    def test_member_touching_a_node_lockfile_is_refused_not_regenerated(self):
        self.write(".stack-land/regen.nodedirs", "# dirs\nweb\n")
        self.write("web/package.json", "{}\n")
        self.write("web/package-lock.json", "{}\n")
        self.base = self.commit("declare node dirs")
        h1 = self.member(1, {"backend/b.txt": "b\n"})
        h2 = self.member(2, {"backend/c.txt": "c\n", "web/package-lock.json": "{\"x\": 1}\n"})
        self.g("checkout", "-q", "-f", "--detach", self.base)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            steps, prs = SL.merge_dropping_conflicts(self.base, [(1, h1), (2, h2)])
        self.assertIn("REFUSED #2: refused by gate regen-lockfile", out.getvalue())
        self.assertEqual([n for n, _ in prs], [1])

    def test_fork_tainted_position_is_deferred_never_regenerated(self):
        h1 = self.member(1, {"backend/b.txt": "b\n"})
        h2 = self.member(2, {"backend/c.txt": "c\n"})
        self.g("checkout", "-q", "-f", "--detach", self.base)
        facts = {"headRepositoryOwner": {"login": "o"}, "title": "t"}
        forks = lambda n: {**facts, "headRefName": f"m{n}", "isCrossRepository": n == 1}
        with mock.patch.object(SL, "pr_facts", side_effect=forks), \
                mock.patch.object(SL.regen_mod(), "run_recipe") as run, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            steps, prs = SL.merge_dropping_conflicts(self.base, [(1, h1), (2, h2)])
        run.assert_not_called()
        self.assertIn("DEFERRED #2: refused by gate regen-defer", out.getvalue())
        self.assertEqual([n for n, _ in prs], [1])

    def test_unshare_unavailable_defers_the_member_and_runs_nothing(self):
        prs = self.conflicting(RECIPE)
        sr = SL.regen_mod()
        with mock.patch.object(sr, "sandbox_problem", return_value="regen sandbox unavailable: test"), \
                mock.patch.object(sr, "run_sandboxed") as run, contextlib.redirect_stdout(io.StringIO()) as out:
            steps, prs2 = SL.merge_dropping_conflicts(self.base, prs)
        self.assertIn("DEFERRED #2: refused by gate regen-sandbox: regen sandbox unavailable: test", out.getvalue())
        self.assertEqual([n for n, _ in prs2], [1])
        run.assert_not_called()


@needs_sandbox
class LandingPhases(BuildAndLand):
    """A retry resumes at the persisted phase: no second push, never a merge before the carry."""
    def land_rounds(self, carry_effect, waits):
        steps, _ = self.build()
        st = self.stack_state(steps)
        SL.wait_for_head.side_effect = waits
        out, carry = self.land_all(st, carry_effect=carry_effect, retry=True)
        return st, out, self.again, carry

    def pushes(self):
        return [c for c in self.pc.calls if c[0] == "git" and "push" in c]

    def merges(self):
        return [c for c in self.pc.calls if c[:3] == ("gh", "pr", "merge")]

    def test_wait_for_head_timeout_then_retry_lands_without_a_second_push(self):
        st, out, again, carry = self.land_rounds(None, [False, True])
        self.assertIn("push done, GitHub not yet reporting the head", out[1])
        self.assertEqual(st["prs"][1]["phase"], "carried")
        self.assertEqual(st["prs"][1]["head"] != self.h2, True)       # the pushed sha was saved at the push
        self.assertEqual(again, [None])
        self.assertEqual(st["landed"], [1, 2])
        self.assertEqual(len(self.pushes()), 1)
        carry.assert_called_once()

    def test_carry_failure_then_retry_still_carries_before_merging(self):
        results, merged_before = iter(["#2 refused by gate regen-carry: x", ""]), []

        def carry(*a):
            merged_before.append(len(self.merges()))
            return next(results)
        st, out, again, carry_mock = self.land_rounds(carry, [True])
        self.assertIn("regen-carry: x", out[1])
        self.assertEqual(merged_before, [1, 1])             # member 2 merged after BOTH carry attempts, never before
        self.assertEqual(st["prs"][1]["phase"], "carried")
        self.assertEqual(again, [None])
        self.assertEqual(len(self.pushes()), 1)
        self.assertEqual(st["landed"], [1, 2])

    def test_a_carry_that_keeps_failing_never_reaches_the_merge(self):
        st, out, again, carry = self.land_rounds(lambda *a: "#2 refused by gate regen-carry: x", [True])
        self.assertIn("regen-carry: x", again[0])
        self.assertEqual(len(self.merges()), 1)
        self.assertEqual(st["landed"], [1])


if __name__ == "__main__":
    unittest.main()
