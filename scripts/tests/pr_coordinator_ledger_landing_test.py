"""pr-coordinator (#96): ledger-derived landing order and the clean-merge approve carry. gh/ledger calls are mocked; the
carry diff check runs against a real throwaway git repo standing in for the patch clone."""
import importlib.machinery, importlib.util, os, subprocess, tempfile, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_ll", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_ll", loader))
loader.exec_module(PC)
D0 = "autobot-ai-d0"


class FakeR:
    def __init__(self, rv): self.rv = rv
    def hgetall(self, k): return dict(self.rv.get(int(k.rsplit(":", 1)[1]), {}))


def pr(n, head, owner=D0):
    return {"number": n, "headRefOid": head, "owner": owner, "why": "", "isDraft": False, "baseRefName": "main"}


class LedgerOrder(unittest.TestCase):
    def test_approved_d0_prs_join_in_arrival_order(self):
        prs = [pr(30, "c" * 40), pr(10, "a" * 40), pr(20, "b" * 40), pr(5, "d" * 40, owner="someone")]
        r = FakeR({10: {"review_verdict": "approve", "review_sha": "a" * 9}, 30: {"review_verdict": "approve", "review_sha": "c" * 40},
                   20: {"review_verdict": "approve", "review_sha": "e" * 40},           # approve for another head
                   5: {"review_verdict": "approve", "review_sha": "d" * 40}})           # not d0's
        self.assertEqual(PC.ledger_order(prs, r), [10, 30])

    def test_blocked_and_carried(self):
        prs = [pr(1, "a" * 40), pr(2, "b" * 40)]
        r = FakeR({1: {"review_verdict": "blocked", "review_sha": "a" * 40},
                   2: {"review_verdict": "approve", "review_sha": "x" * 40, "carried_sha": "b" * 40}})
        self.assertEqual(PC.ledger_order(prs, r), [2])

    def test_order_phase_merges_file_order_first_then_ledger(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        (d / "order.json").write_text("[3]", encoding="utf-8")
        prs = [{"number": n, "why": ""} for n in (1, 2, 3)]
        ordered, order = PC.order_phase(prs, [1, 2, 3], d / "order.json", {}, set(), [], [], {}, ledger=[2, 3])
        self.assertEqual((order, ordered), ([3, 2], [3, 2]))

    def test_without_ledger_prs_existing_behaviour(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        prs = [{"number": n, "why": ""} for n in (1, 2)]
        self.assertEqual(PC.order_phase(prs, [1, 2], d / "none.json", {}, set(), [], [], {}), ([1, 2], []))


def git(repo, *a):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True, env=env).stdout.strip()


def commit(repo, name, text, msg):
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


class Carry(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.repo)])
        git(self.repo, "init", "-q", "-b", "main")
        commit(self.repo, "a.txt", "a\n" * 20, "base")
        commit(self.repo, "b.txt", "b\n", "base b")
        git(self.repo, "checkout", "-q", "-b", "pr")
        self.approved = commit(self.repo, "a.txt", "a\n" * 20 + "pr change\n", "pr")
        git(self.repo, "checkout", "-q", "main")
        self.main2 = commit(self.repo, "b.txt", "b\nmain change\n", "main moves")
        git(self.repo, "checkout", "-q", "pr")
        self._pg, self._sh, self._fc, self._mo, self._rc = PC.PATCH_GIT, PC.sh, PC._fetch_commit, PC.merges_only_main, PC.sh_rc
        self._dry = PC.DRY
        PC.PATCH_GIT, PC._fetch_commit, PC.merges_only_main, PC.DRY = self.repo / ".git", lambda *a, **k: True, lambda o: True, False
        self.carried = []
        PC.sh_rc = lambda *a: self.carried.append(a) or (0, "", "")
        self.parents = {}
        PC.sh = self.fake_gh
        self.addCleanup(lambda: [setattr(PC, k, v) for k, v in dict(PATCH_GIT=self._pg, sh=self._sh, _fetch_commit=self._fc,
                                 merges_only_main=self._mo, sh_rc=self._rc, DRY=self._dry).items()])

    def fake_gh(self, *a):
        sha = a[2].rsplit("/", 1)[1]
        return self.approved if a[-1] == ".sha" else ",".join(self.parents[sha])

    def merge(self, extra=False):
        git(self.repo, "merge", "-q", "--no-ff", "-m", "sync", "main", *(["--no-commit"] if extra else []))
        if extra:
            (self.repo / "c.txt").write_text("sneaked in\n", encoding="utf-8")
            git(self.repo, "add", "c.txt")
            git(self.repo, "commit", "-q", "-m", "sync")
        head = git(self.repo, "rev-parse", "HEAD")
        self.parents[head] = [self.approved, self.main2]
        return head

    def test_clean_merge_carries_and_returns_main_parent(self):
        self.assertEqual(PC.clean_merge_carry(self.approved[:10], self.merge()), self.main2)

    def test_merge_with_extra_content_needs_a_fresh_review(self):
        self.assertEqual(PC.clean_merge_carry(self.approved, self.merge(extra=True)), "")

    def test_other_parent_shapes_are_refused(self):
        head = self.merge()
        self.parents[head] = [self.main2, self.approved]               # approved head is not the first parent
        self.assertEqual(PC.clean_merge_carry(self.approved, head), "")
        self.parents[head] = [self.approved]                           # not a merge
        self.assertEqual(PC.clean_merge_carry(self.approved, head), "")
        self.parents[head] = [self.approved, self.main2]
        PC.merges_only_main = lambda o: False                         # second parent is not on main
        self.assertEqual(PC.clean_merge_carry(self.approved, head), "")

    def test_review_ok_records_a_carry_naming_both_parents(self):
        head = self.merge()
        rv = {"review_verdict": "approve", "review_sha": self.approved[:9]}
        self.assertTrue(PC.review_ok(1, {"headRefOid": head}, rv))
        self.assertEqual(self.carried, [(str(PC.S / "ledger"), "--as", PC.ME, "carry", "1", self.approved[:9], head, self.main2)])

    def test_review_ok_uses_a_recorded_carry_without_gh(self):
        PC.sh = lambda *a: self.fail("no gh call expected")
        rv = {"review_verdict": "approve", "review_sha": "f" * 40, "carried_sha": "e" * 40}
        self.assertTrue(PC.review_ok(2, {"headRefOid": "e" * 40}, rv))

    def test_dirty_merge_is_not_approved(self):
        head = self.merge(extra=True)
        self.addCleanup(setattr, PC, "review_carries", PC.review_carries)
        PC.review_carries = lambda *a: False
        self.assertFalse(PC.review_ok(3, {"headRefOid": head}, {"review_verdict": "approve", "review_sha": self.approved}))
        self.assertEqual(self.carried, [])

    def test_sync_path_carries_when_the_new_head_is_already_there(self):
        seen = []
        self.addCleanup(setattr, PC, "review_ok", PC.review_ok)
        PC.review_ok = lambda n, p, rv=None: seen.append((n, p["headRefOid"]))
        PC.sh = lambda *a: "n" * 40
        PC._carry_after_sync(4, "o" * 40)
        PC.sh = lambda *a: "o" * 40                                   # GitHub has not moved the head yet
        PC._carry_after_sync(4, "o" * 40)
        self.assertEqual(seen, [(4, "n" * 40)])


if __name__ == "__main__":
    unittest.main()
