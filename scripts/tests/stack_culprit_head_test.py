"""stack-land --build must not re-admit an attributed culprit of a red stack at the same head (#228).
A SOLE culprit of a concluded red stack (plain `failure`, every case attributed) is recorded per PR; check_pr refuses
it while its head is unchanged and origin/main has not moved (a verdict naming the stack); a head move, a main
merge, a closed PR or a transient, unattributed or co-culprit attribution leaves it eligible."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, io, os, subprocess, tempfile, threading, time, unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_culprit", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_culprit", loader))
loader.exec_module(SL)
REAL_OWN = SL.own_commits_since
H1, H2, M1, M2 = "a1" * 20, "b2" * 20, "c3" * 20, "d4" * 20
ST = {"id": "s1", "prs": [{"pr": 7, "head": H1}, {"pr": 8, "head": H2}], "landed": []}
FE = "autobot-frontend"
OPEN = {"state": "OPEN", "headRefOid": H1}


def case(who=(), slug=()):
    return {"name": "c", "who": {n: ["f"] for n in who}, "slug": {n: ["g"] for n in slug}}


def job(cases, concl="failure"):
    who = {n: fl for c in cases for n, fl in {**c["slug"], **c["who"]}.items()}
    return {"name": "j", "conclusion": concl, "who": who, "gap": "", "cases": cases}


class Base(unittest.TestCase):
    def setUp(self):
        self.clean()
        self.own = [True]                                         # head moves carry a commit of the PR's own
        self.main, self.diff = [M1], [set()]                      # origin/main's sha; files main changed since a record
        self.facts = {7: dict(OPEN), 8: {"state": "OPEN", "headRefOid": H2}}
        for name, kw in (("fresh_main_sha", {"side_effect": lambda: self.main[0]}),
                         ("main_changed_files", {"side_effect": lambda n, old: self.diff[0]}),
                         ("own_commits_since", {"side_effect": lambda n, old, new: self.own[0]}),
                         ("pr_facts", {"side_effect": lambda n: self.facts[n]})):
            p = mock.patch.object(SL, name, **kw)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.clean)

    @staticmethod
    def clean():
        for p in SL.STATE.glob(".culprit-*"):
            p.unlink()


class Refusal(Base):
    def test_a_recorded_culprit_is_refused_at_its_head_naming_the_stack(self):
        SL.record_culprits(ST, [7])
        why = SL.culprit_problems(7, {"headRefOid": H1})
        self.assertEqual(why, [f"attributed culprit of s1 at {H1[:9]}; "
                               "push a fix (a main change to its files also re-admits)"])
        self.assertTrue(SL.reason_is_verdict(why[0]))
        self.assertEqual(SL.culprit_problems(8, {"headRefOid": H2}), [])

    def test_check_pr_carries_the_refusal_through_admission(self):
        SL.record_culprits(ST, [7])
        f = {"state": "OPEN", "isDraft": False, "baseRefName": "main", "mergeable": "MERGEABLE", "headRefOid": H1,
             "labels": []}
        pcm = mock.Mock()
        pcm._redis.return_value.exists.return_value = False
        pcm.review_ok.return_value = True
        pcm.sh_rc.return_value = (0, "", "")
        with mock.patch.object(SL, "pc", return_value=pcm), mock.patch.object(SL, "thread_problems", return_value=[]):
            self.assertTrue([w for w in SL.admission_problems(7, f) if w.startswith("attributed culprit of s1")])
            self.assertEqual(SL.admission_problems(7, {**f, "headRefOid": H2}), [])

    def test_a_head_move_makes_the_pr_eligible_again(self):
        SL.record_culprits(ST, [7])
        self.assertEqual(SL.culprit_problems(7, {"headRefOid": H2}), [])

    def test_a_main_change_to_a_named_file_re_admits(self):
        SL.record_culprits(ST, [7], {7: {"own.ts"}}, [job([case(who=[7])])])
        self.diff[0] = {"own.ts", "other.md"}                     # main changed the culprit's own file
        self.assertEqual(SL.culprit_problems(7, {"headRefOid": H1}), [])
        SL.record_culprits(ST, [7], {7: {"own.ts"}}, [{**job([case(who=[7])]), "who": {7: ["named.ts"]}}])
        self.diff[0] = {"named.ts"}                               # ... or a file the failure named
        self.assertEqual(SL.culprit_problems(7, {"headRefOid": H1}), [])

    def test_the_partial_lands_own_merge_does_not_re_admit(self):
        SL.record_culprits(ST, [7], {7: {"own.ts"}}, [job([case(who=[7])])])
        self.main[0] = M2                                         # main advanced by the landable members' merge
        self.diff[0] = {"landed_member.ts"}                       # files that share nothing with the culprit's scope
        self.assertEqual(len(SL.culprit_problems(7, {"headRefOid": H1})), 1)

    def test_an_unreadable_main_diff_stays_refused_and_a_record_with_no_main_never_expires(self):
        SL.record_culprits(ST, [7], {7: {"own.ts"}}, [job([case(who=[7])])])
        self.diff[0] = None                                       # git cannot say: fail closed
        self.assertEqual(len(SL.culprit_problems(7, {"headRefOid": H1})), 1)
        self.main[0] = ""
        SL.record_culprits(ST, [7], {7: {"own.ts"}}, [job([case(who=[7])])])
        self.diff[0] = {"own.ts"}
        self.assertEqual(len(SL.culprit_problems(7, {"headRefOid": H1})), 1)

    def test_the_record_stores_a_fresh_main_and_its_scope(self):
        SL.record_culprits(ST, [7], {7: {"b.ts"}}, [{**job([case(who=[7])]), "who": {7: ["a.ts"]}}])
        self.assertEqual(SL.read_culprit(7), {"head": H1, "stack": "s1", "main": M1, "files": ["a.ts", "b.ts"]})

    def test_a_record_older_than_the_ttl_is_ignored_and_pruned(self):
        SL.record_culprits(ST, [7])
        self.assertEqual(len(SL.culprit_problems(7, {"headRefOid": H1})), 1)
        old = time.time() - (SL.STACK_CULPRIT_TTL_H + 1) * 3600
        os.utime(SL.STATE / ".culprit-7", (old, old))
        self.assertEqual(SL.culprit_problems(7, {"headRefOid": H1}), [])
        SL.prune_culprits()
        self.assertEqual(SL.culprit_files(), [])
        self.assertEqual(SL.STACK_CULPRIT_TTL_H, 24.0)

    def test_a_stray_temp_file_is_not_a_record_and_does_not_crash_pruning(self):
        (SL.STATE / ".culprit-7.1.tmp").write_text("{}", encoding="utf-8")
        SL.record_culprits(ST, [7])
        self.assertEqual([n for n, _ in SL.culprit_files()], [7])
        self.assertEqual(len(SL.culprit_problems(7, {"headRefOid": H1})), 1)

    def test_a_corrupt_or_non_object_record_warns_and_refuses_nothing(self):
        for text in ("[1, 2", "[1]", '{"head": 5}'):
            (SL.STATE / ".culprit-7").write_text(text, encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(SL.culprit_problems(7, {"headRefOid": H1}), [])
            self.assertIn("warning: culprit record .culprit-7", err.getvalue())


class MainDiff(unittest.TestCase):
    def run_diff(self, rc, out, err=""):
        with mock.patch.object(SL, "git", return_value=(rc, out, err)) as g, redirect_stderr(io.StringIO()) as e:
            return SL.main_changed_files(7, "ab" * 20), g.call_args.args, e.getvalue()

    def test_names_with_spaces_and_non_ascii_characters_survive_a_nul_separated_diff(self):
        got, args, _ = self.run_diff(0, "dir/a b.ts\0src/\u00e9t\u00e9.vue\0")
        self.assertEqual(got, {"dir/a b.ts", "src/\u00e9t\u00e9.vue"})
        self.assertEqual(args[:3], ("diff", "-z", "--name-only"))

    def test_an_unreadable_diff_warns_naming_the_pr_and_the_recorded_sha(self):
        got, _, warn = self.run_diff(128, "", "bad object")
        self.assertIsNone(got)
        self.assertIn("#7", warn)
        self.assertIn("abababab", warn)


TREE = "7e" * 20
C1, C2, C3, MS1, MS2, OTHER = ("c1" * 20, "c2" * 20, "c3" * 20, "e1" * 20, "e2" * 20, "f0" * 20)


class HeadMoves(Base):
    """A head move clears the record only with a commit of the PR's own; merges of origin/main alone do not (#232)."""
    def setUp(self):
        super().setUp()
        self.rows, self.rc, self.calls = [], {}, []               # rev-list rows; forced rc by subcommand; git calls
        self.anc, self.ids, self.mt = 0, {}, (0, TREE + "\n", "")   # old is an ancestor; patch shas per ref; merge-tree
        self.names, self.blobs = {}, {}                           # `diff --name-only a b` sets; `rev-parse ref:path`
        p = mock.patch.multiple(SL, git=mock.Mock(side_effect=self.git), fetch_overlap=mock.DEFAULT,
                                ensure_scratch=mock.DEFAULT, patch_id=lambda text: text,
                                own_commits_since=REAL_OWN)
        SL._HISTORY_WARNED.clear()
        p.start()
        self.addCleanup(p.stop)

    def git(self, *a, **k):
        self.calls.append(a)
        if a[0] in self.rc:
            return self.rc[a[0]], "", "forced"
        if a[:2] == ("merge-base", "--is-ancestor"):
            return (0 if a[2] in (MS1, MS2) else 1) if a[3] == "origin/main" else self.anc, "", ""
        if a[0] == "merge-base":
            return 0, "mb\n", ""
        if a[:4] == ("diff", "-z", "--name-only", "--no-renames"):
            return 0, "\0".join(sorted(self.names.get((a[4], a[5]), ()))), ""
        if a[:2] == ("ls-tree", "-z"):
            blob = self.blobs.get(f"{a[2]}:{a[4]}")
            return 0, f"100644 blob {blob}\t{a[4]}\0" if blob else "", ""
        if a[:2] == ("rev-list", "--parents"):
            return 0, "\n".join(" ".join(r) for r in self.rows) + "\n", ""
        if a[:2] == ("rev-list", "--no-merges"):
            return 0, " ".join(self.ids.get(a[2], [])) + "\n", ""
        if a[0] == "show":
            return 0, f"diff --git a/f b/f\nindex 1..2\n@@ -1,2 +1,2 @@ ctx\n+{a[-1]}\n", ""
        if a[0] == "merge-tree":
            return self.mt
        if a[:2] == ("rev-parse", f"{C2}^{{tree}}") or a[0] == "rev-parse":
            return 0, TREE + "\n", ""
        return 0, "", ""

    def refused(self, head):
        return len(SL.culprit_problems(7, {"headRefOid": head}))

    def test_a_head_made_only_of_merges_of_origin_main_keeps_the_record_and_the_refusal(self):
        SL.record_culprits(ST, [7])
        self.rows = [[C2, C1, MS2], [C1, H1, MS1]]                # two bot merges of main, the second on the first
        self.assertEqual(self.refused(C2), 1)
        SL.prune_culprits()
        self.facts[7]["headRefOid"] = C2
        SL.prune_culprits()
        self.assertEqual([n for n, _ in SL.culprit_files()], [7])

    def test_a_head_with_a_commit_of_the_prs_own_clears_the_record(self):
        SL.record_culprits(ST, [7])
        for rows in ([[C3, C2], [C2, C1, MS2], [C1, H1, MS1]],         # a non-merge commit after the merges
                     [[C2, C1, OTHER], [C1, H1, MS1]]):                # a merge of something that is not main
            self.rows = rows
            self.assertEqual(self.refused(C3), 0, rows)
        self.facts[7]["headRefOid"] = C3
        SL.prune_culprits()
        self.assertEqual(SL.culprit_files(), [])

    def test_an_unreadable_history_keeps_the_record_with_a_warning(self):
        SL.record_culprits(ST, [7])
        self.rc["merge-base"] = 128                               # git cannot read it
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(self.refused(C3), 1)
        self.assertIn("unreadable", err.getvalue())

    def test_a_recorded_head_that_is_gone_is_a_rewritten_history_and_clears(self):
        SL.record_culprits(ST, [7])
        self.rc["cat-file"] = 1                                   # `old` is not in the repository any more
        self.assertEqual(self.refused(C3), 0)

    def test_a_rebase_keeps_the_record_only_when_the_patches_are_the_same(self):
        SL.record_culprits(ST, [7])
        self.anc = 1                                              # `old` is no longer an ancestor: rebased / rewritten
        self.ids = {H1: ["p1", "p2"], C3: ["p1", "p2"]}
        self.assertEqual(self.refused(C3), 1)                     # same patch ids: a pure rebase onto newer main
        self.ids = {H1: ["p1", "p2"], C3: ["p1", "p9"]}
        self.assertEqual(self.refused(C3), 0)                     # a changed patch is the PR's own work

    def test_an_evil_merge_counts_as_own_by_merge_tree(self):
        SL.record_culprits(ST, [7])
        self.rows = [[C1, H1, MS1]]
        self.mt = (0, "ab" * 20 + "\n", "")                       # merge-tree's tree differs from the commit's
        self.assertEqual(self.refused(C1), 0)
        self.mt = (1, "", "")                                     # conflicts: the resolution is the PR's work
        self.assertEqual(self.refused(C1), 0)
        self.mt = (128, "", "boom")                               # a real merge-tree failure: fail closed
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(self.refused(C1), 1)
        self.assertIn("merge-tree failed", err.getvalue())

    def test_without_merge_tree_the_file_set_check_decides(self):
        SL.record_culprits(ST, [7])
        self.rows = [[C1, H1, MS1]]
        self.mt = (129, "", "unknown option --write-tree")                     # git 2.34: no --write-tree
        self.names = {("mb", MS1): {"m.txt"}, ("mb", H1): {"p.txt"}, (H1, C1): {"m.txt"}}
        self.blobs = {f"{C1}:m.txt": "b1", f"{MS1}:m.txt": "b1"}
        self.assertEqual(self.refused(C1), 1)                     # only main's file, with main's content: clean
        self.blobs[f"{C1}:m.txt"] = "b2"                          # the merge changed it: evil
        self.assertEqual(self.refused(C1), 0)
        self.blobs[f"{C1}:m.txt"] = "b1"
        self.names[(H1, C1)] = {"m.txt", "hand.txt"}              # a file no main parent changed: a hand edit
        self.assertEqual(self.refused(C1), 0)
        self.names[(H1, C1)] = {"m.txt"}
        self.names[("mb", H1)] = {"m.txt"}                        # the PR changed it too: a conflict resolution
        self.assertEqual(self.refused(C1), 0)

    def test_a_file_deleted_by_main_and_by_the_merge_is_clean(self):
        SL.record_culprits(ST, [7])
        self.rows = [[C1, H1, MS1]]
        self.mt = (129, "", "unknown option --write-tree")
        self.names = {("mb", MS1): {"gone.txt"}, ("mb", H1): set(), (H1, C1): {"gone.txt"}}
        self.assertEqual(self.refused(C1), 1)                     # absent in both: same blob ""
        self.blobs[f"{C1}:gone.txt"] = "b1"                       # the merge kept it: not what main did
        self.assertEqual(self.refused(C1), 0)

    def test_an_unreadable_history_is_warned_once_per_pr_and_head(self):
        SL.record_culprits(ST, [7])
        self.rc["merge-base"] = 128
        err = io.StringIO()
        with redirect_stderr(err):
            self.refused(C3)
            self.refused(C3)
            SL.begin_planning_pass()
            self.addCleanup(SL.end_planning_pass)
            self.refused(C3)
        self.assertEqual(err.getvalue().count("unreadable"), 1)

    def test_origin_main_is_fetched_eagerly_at_the_start_of_a_pass_when_a_record_exists(self):
        SL.record_culprits(ST, [7])
        SL.begin_planning_pass()
        self.addCleanup(SL.end_planning_pass)
        self.assertEqual(len([c for c in self.calls if c[0] == "fetch"]), 1)

    def test_a_failed_main_fetch_is_remembered_for_the_pass_with_one_warning(self):
        SL.record_culprits(ST, [7])
        self.rc["fetch"] = 128
        err = io.StringIO()
        with redirect_stderr(err):
            SL.begin_planning_pass()
            self.addCleanup(SL.end_planning_pass)
            self.assertEqual(self.refused(C1), 1)
            self.assertEqual(self.refused(C1), 1)
        self.assertEqual(len([c for c in self.calls if c[0] == "fetch"]), 1)
        self.assertEqual(err.getvalue().count("fetch of origin/main failed:"), 1)

    def test_an_octopus_merge_of_main_only_is_main_only(self):
        SL.record_culprits(ST, [7])
        self.rows = [[C2, H1, MS1, MS2]]
        self.assertEqual(self.refused(C2), 1)
        self.rows = [[C2, H1, MS1, OTHER]]                        # one parent is not an origin/main ancestor
        self.assertEqual(self.refused(C2), 0)

    def test_the_history_is_read_once_per_planning_pass(self):
        SL.record_culprits(ST, [7])
        self.rows = [[C1, H1, MS1]]
        SL.begin_planning_pass()
        self.addCleanup(SL.end_planning_pass)
        for _ in range(3):
            self.assertEqual(self.refused(C1), 1)
        self.assertEqual(len([c for c in self.calls if c[:2] == ("rev-list", "--parents")]), 1)
        self.assertEqual(len([c for c in self.calls if c[0] == "fetch"]), 1)       # origin/main fetched once

    def test_main_moved_in_a_named_file_still_re_admits_a_merges_only_head(self):
        SL.record_culprits(ST, [7], {7: {"own.ts"}}, [job([case(who=[7])])])
        self.rows = [[C1, H1, MS1]]
        self.assertEqual(self.refused(C1), 1)
        self.diff[0] = {"own.ts"}                                 # main changed a file the failure named
        self.assertEqual(self.refused(C1), 0)


def clean_env():
    """No inherited GIT_* (a pre-commit hook runs with GIT_INDEX_FILE set: a test repo must never use it)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    ident = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
             "GIT_COMMITTER_EMAIL": "t@t"}
    return {**env, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", **ident}


def git_in(d, *a):
    return subprocess.run(["git", "-C", str(d), *a], env=clean_env(), text=True, capture_output=True,
                          check=True).stdout.strip()


_WRITE_TREE = []


def merge_tree_supported():
    """Whether this git has `merge-tree --write-tree` (2.38+): probed on first use, never at import."""
    if not _WRITE_TREE:
        with tempfile.TemporaryDirectory() as d:
            git_in(d, "init", "-q")
            git_in(d, "commit", "-q", "--allow-empty", "-m", "x")
            _WRITE_TREE.append(subprocess.run(["git", "-C", d, "merge-tree", "--write-tree", "HEAD", "HEAD"],
                                              env=clean_env(), capture_output=True).returncode == 0)
    return _WRITE_TREE[0]


class RealRepo(Base):
    """own_commits_since against real git: an origin with a PR ref, a scratch clone, a real main merge (#232)."""
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.o, self.sc = Path(tmp.name) / "origin", Path(tmp.name) / "scratch"
        git_in(tmp.name, "init", "-q", "-b", "main", str(self.o))
        self.commit("a.txt", "base\n")
        git_in(self.o, "checkout", "-q", "-b", "pr")
        self.commit("p.txt", "own\n")
        self.old = git_in(self.o, "rev-parse", "HEAD")
        git_in(self.o, "update-ref", "refs/pull/7/head", self.old)
        git_in(tmp.name, "clone", "-q", str(self.o), str(self.sc))
        for p in (mock.patch.object(SL, "SCRATCH", self.sc), mock.patch.object(SL, "own_commits_since", REAL_OWN)):
            p.start()
            self.addCleanup(p.stop)
        SL._OVERLAP_FETCHED.clear()

    def commit(self, name, text):
        (self.o / name).write_text(text, encoding="utf-8")
        git_in(self.o, "add", name)
        git_in(self.o, "commit", "-q", "-m", name)

    def head(self):
        new = git_in(self.o, "rev-parse", "HEAD")
        git_in(self.o, "update-ref", "refs/pull/7/head", new)
        return new

    def main_moves(self, name="m.txt", text="main moved\n"):
        git_in(self.o, "checkout", "-q", "main")
        self.commit(name, text)
        git_in(self.o, "checkout", "-q", "pr")

    def test_a_real_merge_of_main_keeps_the_record(self):
        self.main_moves()
        git_in(self.o, "merge", "-q", "--no-ff", "main", "-m", "merge main")
        self.assertIs(SL.own_commits_since(7, self.old, self.head()), False)

    def test_a_real_merge_that_also_edits_a_file_is_the_prs_own(self):
        self.main_moves()
        git_in(self.o, "merge", "-q", "--no-ff", "--no-commit", "main")
        (self.o / "hand.txt").write_text("smuggled\n", encoding="utf-8")
        git_in(self.o, "add", "hand.txt")
        git_in(self.o, "commit", "-q", "-m", "evil merge")
        self.assertIs(SL.own_commits_since(7, self.old, self.head()), True)

    def test_a_chmod_only_hand_edit_of_a_merge_is_the_prs_own(self):
        self.main_moves()
        git_in(self.o, "merge", "-q", "--no-ff", "--no-commit", "main")
        git_in(self.o, "update-index", "--chmod=+x", "m.txt")        # same blob, different mode
        git_in(self.o, "commit", "-q", "-m", "chmod merge")
        self.assertIs(SL.own_commits_since(7, self.old, self.head()), True)

    def test_a_rename_is_a_delete_and_an_add(self):
        self.commit("q.txt", "x\n")
        git_in(self.o, "mv", "q.txt", "r.txt")
        git_in(self.o, "commit", "-q", "-m", "rename")
        new = git_in(self.o, "rev-parse", "HEAD")
        git_in(self.sc, "fetch", "-q", "origin", "+refs/heads/*:refs/remotes/origin/*")
        self.assertEqual(SL.changed_names(f"{new}~1", new), {"q.txt", "r.txt"})

    def test_two_patches_that_differ_only_in_invalid_utf8_bytes_are_never_the_same(self):
        """Decoded, a latin-1 e-acute and e-grave both read as U+FFFD: the two patches shared a patch id."""
        heads = []
        for branch, byte in (("acute", b"\xe9"), ("grave", b"\xe8")):
            git_in(self.o, "checkout", "-q", "-B", branch, "main")
            (self.o / "latin.txt").write_bytes(b"caf" + byte + b"\n")
            git_in(self.o, "add", "latin.txt")
            git_in(self.o, "commit", "-q", "-m", branch)
            heads.append(f"origin/{branch}")
        git_in(self.sc, "fetch", "-q", "origin", "+refs/heads/*:refs/remotes/origin/*")
        self.assertFalse(SL.same_patches(*heads))                     # compared as bytes, never refused
        self.assertTrue(SL.same_patches(heads[0], heads[0]))
        with self.assertRaisesRegex(OSError, "not valid UTF-8"):
            SL.locale_blob(heads[0], "latin.txt")

    def test_a_literal_replacement_character_is_valid_utf8_and_read_normally(self):
        """U+FFFD that the file really holds is not a decoding failure: its patch (context lines too) and its locale
        blob are read, so a fixed culprit is not kept until its record expires (#359)."""
        text = '{\n "a": "\ufffd"\n}'
        self.commit("en.json", text + "\n")
        git_in(self.sc, "fetch", "-q", "origin", "+refs/heads/*:refs/remotes/origin/*")
        self.assertEqual(len(SL.own_patch_ids("origin/pr")), 2)
        self.assertTrue(SL.same_patches("origin/pr", "origin/pr"))
        self.assertEqual(SL.locale_blob("origin/pr", "en.json"), text)

    def test_an_empty_commit_has_no_patch_id_and_patch_id_is_bounded(self):
        git_in(self.o, "commit", "-q", "--allow-empty", "-m", "empty")
        git_in(self.sc, "fetch", "-q", "origin", "+refs/heads/*:refs/remotes/origin/*")
        self.assertEqual(len(SL.own_patch_ids("origin/pr")), 1)       # only p.txt's patch, not the empty commit
        with mock.patch.object(SL.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout=b"abc def\n", stderr=b"")
            self.assertEqual(SL.patch_id(b"diff"), "abc")
        self.assertEqual(run.call_args.kwargs["timeout"], SL.GIT_STEP_TIMEOUT)

    def test_a_real_merge_that_resolved_a_conflict_is_the_prs_own(self):
        self.main_moves("p.txt", "main changed the PR's file\n")
        self.commit("p.txt", "pr changed it too\n")
        self.assertEqual(subprocess.run(["git", "-C", str(self.o), "merge", "--no-ff", "-q", "main"],
                                        env=clean_env(), capture_output=True).returncode, 1)
        (self.o / "p.txt").write_text("resolved\n", encoding="utf-8")
        git_in(self.o, "add", "p.txt")
        git_in(self.o, "commit", "-q", "-m", "resolve")
        self.assertIs(SL.own_commits_since(7, self.old, self.head()), True)

    def test_a_real_octopus_merge_of_main_commits_keeps_the_record(self):
        self.main_moves("m1.txt", "one\n")
        git_in(self.o, "checkout", "-q", "-b", "side", "main~1")
        self.commit("s.txt", "side\n")
        git_in(self.o, "checkout", "-q", "main")
        git_in(self.o, "merge", "-q", "--no-ff", "side", "-m", "main takes side")
        m1, side = git_in(self.o, "rev-parse", "main^1"), git_in(self.o, "rev-parse", "main^2")
        git_in(self.o, "checkout", "-q", "pr")
        git_in(self.o, "merge", "-q", "--no-ff", m1, side, "-m", "octopus")
        self.assertIs(SL.own_commits_since(7, self.old, self.head()), False)

    def test_a_real_rebase_with_the_same_patches_keeps_the_record(self):
        self.main_moves()
        git_in(self.o, "rebase", "-q", "main")
        self.assertIs(SL.own_commits_since(7, self.old, self.head()), False)

    def test_a_real_merge_is_clean_by_merge_tree_where_git_has_it(self):
        if not merge_tree_supported():
            self.skipTest("git here has no merge-tree --write-tree (2.38+); the file-set tests above cover it")
        self.main_moves()
        git_in(self.o, "merge", "-q", "--no-ff", "main", "-m", "merge main")
        self.assertIs(SL.own_commits_since(7, self.old, self.head()), False)

    def test_a_real_non_merge_commit_is_the_prs_own(self):
        self.commit("q.txt", "more own work\n")
        self.assertIs(SL.own_commits_since(7, self.old, self.head()), True)

    def test_a_real_force_push_of_a_changed_patch_is_the_prs_own(self):
        git_in(self.o, "checkout", "-q", "main")
        git_in(self.o, "checkout", "-q", "-B", "pr2")
        self.commit("p.txt", "different own work\n")
        self.assertIs(SL.own_commits_since(7, self.old, self.head()), True)


class Pruning(Base):
    def test_a_write_drops_records_whose_head_moved_or_whose_pr_is_closed(self):
        SL.record_culprits(ST, [7, 8])
        self.assertEqual([n for n, _ in SL.culprit_files()], [7, 8])
        self.facts[7]["headRefOid"] = H2                          # #7's head moved
        self.facts[8]["state"] = "CLOSED"                         # #8 is no longer open
        self.facts[9] = {"state": "OPEN", "headRefOid": H1}
        SL.record_culprits({"id": "s2", "prs": [{"pr": 9, "head": H1}]}, [9])
        self.assertEqual([n for n, _ in SL.culprit_files()], [9])

    def test_an_unreadable_pr_keeps_its_record_with_a_warning_for_any_error(self):
        SL.record_culprits(ST, [7])
        for exc in (RuntimeError("boom"), SystemExit(1)):
            self.facts = type("Boom", (), {"__getitem__": lambda self_, k, e=exc: (_ for _ in ()).throw(e)})()
            err = io.StringIO()
            with redirect_stderr(err):
                SL.prune_culprits()
            self.assertIn("kept, PR state unreadable", err.getvalue())
            self.assertEqual([n for n, _ in SL.culprit_files()], [7])

    def test_two_writers_both_survive(self):
        self.facts[8] = {"state": "OPEN", "headRefOid": H2}
        ts = [threading.Thread(target=SL.record_culprits, args=({"id": f"s{n}", "prs": [{"pr": n, "head": h}]}, [n]))
              for n, h in ((7, H1), (8, H2))]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual({SL.read_culprit(n)["stack"] for n in (7, 8)}, {"s7", "s8"})


class SoleAttribution(Base):
    ORDER, FILES = [7, 8, 9], {7: {f"{FE}/src/a.ts"}, 8: {f"{FE}/src/b.ts"}, 9: {"autobot-backend/x.py"}}

    def plan(self, jobs, churn=()):
        why, culprits, _ = SL.partial_plan(self.ORDER, self.FILES, jobs, churn=churn)
        return why, culprits, SL.sole_culprits(why, jobs)

    def test_one_owner_of_a_case_is_a_sole_culprit(self):
        self.assertEqual(self.plan([job([case(who=[7])])]), ("", [7], [7]))

    def test_a_slug_only_case_with_churn_co_culprits_records_nothing(self):
        why, culprits, sole = self.plan([job([case(slug=[7])])], churn=[8])
        self.assertEqual((why, culprits, sole), ("", [7, 8], []))

    def test_an_all_frontend_blame_of_several_members_records_nothing(self):
        why, culprits, sole = self.plan([job([case(who=[7, 8])])])
        self.assertEqual((why, culprits, sole), ("", [7, 8], []))

    def test_an_unattributed_plan_records_nothing(self):
        why, _, sole = self.plan([job([case()])])
        self.assertTrue(why)
        self.assertEqual(sole, [])

    def test_only_a_plain_failure_conclusion_records(self):
        for concl in ("cancelled", "timed_out", "startup_failure"):
            self.assertEqual(SL.sole_culprits("", [job([case(who=[7])], concl)]), [], concl)
        self.assertEqual(SL.sole_culprits("", [job([case(who=[7])])]), [7])


class Recording(Base):
    def attribute(self, jobs, why="", rc=("completed", "failure", "", "")):
        return mock.patch.multiple(SL, run_info=mock.Mock(return_value=rc),
                                   attribute_red_stack=mock.Mock(return_value=(why, [7], [], {}, jobs)))

    def test_a_refused_partial_land_still_records_a_sole_attribution(self):
        with self.attribute([job([case(who=[7])])]):
            SL.note_attributed_culprits(ST)
        self.assertEqual(SL.read_culprit(7)["main"], M1)

    def test_a_run_that_is_not_a_plain_failure_records_nothing(self):
        for rc in (("completed", c, "", "") for c in ("cancelled", "timed_out", "startup_failure")):
            with self.attribute([job([case(who=[7])])], rc=rc):
                SL.note_attributed_culprits(ST)
        with self.attribute([job([case(who=[7])])], rc=("in_progress", "", "", "")):
            SL.note_attributed_culprits(ST)
        with self.attribute([job([case(who=[7])])], why="a case nobody owns"):
            SL.note_attributed_culprits(ST)
        with mock.patch.object(SL, "run_info", side_effect=SystemExit(1)):
            SL.note_attributed_culprits(ST)
        self.assertEqual(SL.culprit_files(), [])

    def test_cmd_land_partial_records_sole_culprits_when_the_plan_is_definite(self):
        patches = dict(load=dict(ST), untested_since="", split_gate=None, land_partial=0,
                       attribute_red_stack=("", [7], [8], {}, [job([case(who=[7])])]))
        with mock.patch.multiple(SL, **{k: mock.Mock(return_value=v) for k, v in patches.items()}):
            SL.cmd_land_partial("s1")
        self.assertEqual(SL.read_culprit(7)["stack"], "s1")

    def test_the_untested_refusal_records_before_it_dies(self):
        with mock.patch.object(SL, "load", return_value=dict(ST)), \
                mock.patch.object(SL, "untested_since", return_value="s0"), \
                self.attribute([job([case(who=[7])])]):
            with self.assertRaises(SystemExit):
                SL.cmd_land_partial("s1")
        self.assertIsNotNone(SL.read_culprit(7))


if __name__ == "__main__":
    unittest.main()
