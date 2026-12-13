"""stack-land generated-file regeneration (#180) on a REAL temp git repo: a conflict confined to a generated file is
resolved and the TARGET repo's recipe rewrites it; the landing sync commit is accepted only when the tree main reaches
equals the tree the stack tested at that position; hand-written conflicts still drop/refuse;
no recipe is a loud error."""
import contextlib, importlib.machinery, importlib.util, io, os, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("sl_regen", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_regen", ld))
ld.exec_module(SL)

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
API = "autobot-frontend/src/types/generated/api.ts"
# The target repo's recipe: api.ts is a pure function of backend/*.txt (REGEN_PLANT lets a test skew one byte).
RECIPE = (f'#!/bin/sh\nmkdir -p "$(dirname {API})"\ncat backend/*.txt > {API}\n'
          f'printf "%s" "${{REGEN_PLANT:-}}" >> {API}\n')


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

    def land_all(self, st):
        """Land every member through land_one; gh pr merge is a real merge commit on main in the scratch repo."""
        self.g("branch", "-f", "main", self.base)

        def merge(cmd):
            head = cmd[cmd.index("--match-head-commit") + 1]
            main = self.g("rev-parse", "main")
            self.g("update-ref", "refs/heads/main", self.g("commit-tree", f"{self.tree_after(main, head)}", "-p", main,
                                                           "-p", head, "-m", "merge"))
        self.pc.merge_hook = merge
        with mock.patch.object(SL, "live_main", side_effect=lambda: self.g("rev-parse", "main")), \
                mock.patch.object(SL, "carry_generated", return_value="") as carry:
            return [SL.land_one(st, s) for s in st["prs"]], carry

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
        with mock.patch.dict(os.environ, {"REGEN_PLANT": "x"}):
            out, carry = self.land_all(st)
        self.assertEqual(out[0], None)
        self.assertIn("refused by gate regen-tree", out[1])
        self.assertEqual(st["landed"], [1])
        carry.assert_not_called()
        self.assertEqual(self.g("branch", "--list", "m2", "--format=%(objectname)"), self.h2)   # branch not pushed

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

    def test_missing_recipe_is_a_loud_refusal_never_a_deferral(self):
        self.g("rm", "-q", "-f", ".stack-land/regen")
        self.base = self.commit("no recipe declared")
        heads = []
        for n, name in ((1, "b"), (2, "c")):      # authors regenerate by hand: api.ts differs from each side
            self.g("checkout", "-q", "-f", "-B", f"m{n}", self.base)
            self.write(f"backend/{name}.txt", f"{name}\n")
            self.write(API, f"a\n{name}")
            heads.append(self.commit(f"member {n}"))
        self.g("checkout", "-q", "-f", "--detach", self.base)
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            SL.merge_chain(self.base, [(1, heads[0]), (2, heads[1])], regen=True)
        self.assertIn("no regen recipe declared", err.getvalue())


if __name__ == "__main__":
    unittest.main()
