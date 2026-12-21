"""member_files (shared by --partial and --without): `--no-renames`, the recorded head, a failed diff is a die, and
a member's files are ITS OWN changes, not main's content it merged in at build (#263). Own-changes cases: real git."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_mf", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_mf", loader))
loader.exec_module(SL)
ST = {"base": "b" * 40, "prs": [{"pr": 1, "head": "h1" * 20}, {"pr": 2, "head": "h2" * 20}]}


def fake_git(on_main):
    """git stub: the ancestor probe answers `on_main`; a merge-base is `m`; the diff lists three files."""
    def run(*a, **kw):
        if a[:2] == ("merge-base", "--is-ancestor"):
            return (0 if on_main else 1), "", ""
        if a[0] == "merge-base":
            return 0, "m" * 40 + "\n", ""
        return 0, "a.py\nold.py\nnew.py\n", ""
    return run


class MemberFiles(unittest.TestCase):
    def test_reads_the_three_dot_diff_with_no_renames_from_the_recorded_base_for_a_member_on_main(self):
        with mock.patch.object(SL, "git", side_effect=fake_git(True)) as g:
            self.assertEqual(SL.member_files(ST), {1: {"a.py", "old.py", "new.py"}, 2: {"a.py", "old.py", "new.py"}})
        diffs = [c.args for c in g.call_args_list if c.args[0] == "diff"]
        self.assertEqual(diffs[0], ("diff", "--no-renames", "--name-only", f"{'b' * 40}...{'h1' * 20}"))

    def test_a_member_not_on_main_starts_at_its_merge_base_with_main(self):
        with mock.patch.object(SL, "git", side_effect=fake_git(False)) as g:
            SL.member_files(ST)
        diffs = [c.args for c in g.call_args_list if c.args[0] == "diff"]
        self.assertEqual(diffs[0][-1], f"{'m' * 40}...{'h1' * 20}")

    def test_a_failed_diff_dies_instead_of_returning_an_empty_set(self):
        def run(*a, **kw):
            return (0, "", "") if a[:2] == ("merge-base", "--is-ancestor") else (128, "", "bad revision")
        with mock.patch.object(SL, "git", side_effect=run):
            with self.assertRaises(SystemExit) as cm, mock.patch("sys.stderr"):
                SL.member_files(ST)
        self.assertEqual(cm.exception.code, 1)

    def test_origin_main_is_fetched_before_any_member_is_placed_on_it(self):
        order = []
        with mock.patch.object(SL, "fetch_main_once", side_effect=lambda: order.append("fetch")), \
                mock.patch.object(SL, "git", side_effect=lambda *a, **k: (order.append(a[0]), fake_git(True)(*a))[1]):
            SL.member_files(ST)
        self.assertEqual(order[0], "fetch")

    def test_a_failed_fetch_of_main_dies_naming_it(self):
        with mock.patch.object(SL, "fetch_main_once", side_effect=OSError("fetch of origin/main failed")), \
                mock.patch.object(SL, "git") as g, self.assertRaises(SystemExit) as cm, mock.patch("sys.stderr"):
            SL.member_files(ST)
        self.assertEqual(cm.exception.code, 1)
        g.assert_not_called()

    def test_an_unanswerable_ancestor_probe_dies(self):
        with mock.patch.object(SL, "git", return_value=(128, "", "bad object")):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                SL.member_files(ST)


class OwnChanges(unittest.TestCase):
    """Replay of stack 20261220-2052: members synced at build merged main in AFTER the base was read."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.sh("init", "-q", "-b", "main")
        self.commit("m0", {"base.py": "".join(f"line {i}\n" for i in range(12))})
        self.base = self.rev("HEAD")                         # the stack base, read first
        self.commit("m1", {"base.py": self.edit_line(0, "main edit")})      # main moves before the sync
        self.main = self.rev("HEAD")
        self.sh("update-ref", "refs/remotes/origin/main", self.main)

    def edit_line(self, i, text):
        lines = (self.repo / "base.py").read_text(encoding="utf-8").splitlines(keepends=True)
        lines[i] = text + "\n"
        return "".join(lines)

    def sh(self, *a):
        r = subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                           capture_output=True, text=True, check=True)
        return r.stdout.strip()

    def rev(self, ref):
        return self.sh("rev-parse", ref)

    def commit(self, msg, files):
        for name, body in files.items():
            (self.repo / name).write_text(body, encoding="utf-8")
        self.sh("add", "-A")
        self.sh("commit", "-q", "-m", msg)

    def synced_member(self, branch, files):
        """A PR branched at the base, then update-branch'd onto the moved main (a merge commit)."""
        self.sh("checkout", "-q", "-b", branch, self.base)
        self.commit(f"{branch} work", files)
        self.sh("merge", "-q", "--no-ff", "-m", "sync", self.main)
        head = self.rev("HEAD")
        self.sh("checkout", "-q", "main")
        return head

    def files(self, heads):
        st = {"base": self.base, "prs": [{"pr": n, "head": h} for n, h in heads.items()]}
        with mock.patch.object(SL, "SCRATCH", self.repo), mock.patch.object(SL, "fetch_main_once"):
            return SL.member_files(st)

    def test_main_content_merged_in_at_build_is_not_the_members_own(self):
        head = self.synced_member("pr-a", {"media.py": "x"})
        self.assertEqual(self.files({1: head})[1], {"media.py"})

    def test_replay_the_non_culprit_is_landable_when_only_main_content_overlaps_the_culprit(self):
        culprit = self.synced_member("pr-c", {"base.py": self.edit_line(11, "culprit edit"), "t_c.py": "t"})
        member = self.synced_member("pr-m", {"media.py": "x"})
        files = self.files({1: culprit, 2: member})
        job = {"name": "shard-7", "conclusion": "failure", "who": {1: ["t_c.py"]}, "gap": "", "cases": []}
        why, culprits, landable = SL.partial_plan([1, 2], files, [job])
        self.assertEqual((why, culprits, landable), ("", [1], [2]))

    def test_a_workflow_only_member_is_landable_unless_a_failure_names_its_file(self):
        files = {1: {"t_c.py"}, 2: {".github/workflows/cache.yml", "repo_tests/a_test.py"}}
        job = {"name": "shard-7", "conclusion": "failure", "who": {1: ["t_c.py"]}, "gap": "", "cases": []}
        self.assertEqual(SL.partial_plan([1, 2], files, [job])[2], [2])
        named = {"name": "gate", "conclusion": "failure", "who": {2: [".github/workflows/cache.yml"]}, "gap": "",
                 "cases": []}
        _, culprits, landable = SL.partial_plan([1, 2], files, [job, named])
        self.assertEqual((culprits, landable), ([1, 2], []))

    def test_a_member_already_on_main_keeps_the_recorded_base(self):
        self.sh("checkout", "-q", "-b", "pr-x", self.base)
        self.commit("x", {"x.py": "1"})
        head = self.rev("HEAD")
        self.sh("checkout", "-q", "main")
        self.sh("merge", "-q", "--no-ff", "-m", "land x", "pr-x")
        self.sh("update-ref", "refs/remotes/origin/main", self.rev("HEAD"))
        self.assertEqual(self.files({1: head})[1], {"x.py"})


if __name__ == "__main__":
    unittest.main()
