"""#359: scratch_work, the lock held across every sequence that leaves state in the scratch repo's HEAD, index or work
tree (merge_chain, the pure-sync recompute, a land's regen sync up to the commit it pushes), so a --plan, which takes
no stack lock, never resets a build's or a land's merge half-way. Each scripted step reads whether the lock is held
through another open file description of the lock file (flock locks conflict across them, also within one process).
Hermetic: git, GitHub and the coordinator are scripted; the lock file lives in this test's own temp dir."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, fcntl, importlib.machinery, importlib.util, tempfile, threading, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_scratch_work", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_scratch_work", loader))
loader.exec_module(SL)

P0, P1 = "1" * 40, "2" * 40         # a bot merge's parents: P1 is on origin/main
SYNC = "c" * 40                     # a land's regen sync commit


class ScratchWork(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(SL, "SCRATCH", Path(tmp.name) / "repo"))
        self.lock = Path(tmp.name) / "scratch-work.lock"
        self.seen = []                  # (step, lock held), in call order

    def held(self):
        """True while the lock is held elsewhere: what a --plan's reset would wait for."""
        with open(self.lock, "a", encoding="utf-8") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(f, fcntl.LOCK_UN)
            return False

    def step(self, name, result=None):
        def run(*a, **k):
            self.seen.append((name, self.held()))
            return result
        return run

    def git(self, heads=(), main=(P1,)):
        """The scratch repo's git: `rev-parse HEAD` answers `heads` in turn; `main` is on origin/main."""
        it = iter(heads)
        def git(*a, **k):
            self.seen.append((" ".join(a[:2]), self.held()))
            if a == ("rev-parse", "HEAD"):
                return 0, next(it, "h" * 40), ""
            if a[:2] == ("merge-base", "--is-ancestor"):
                return (0 if a[2] in main else 1), "", ""
            return 0, "t" * 40, ""
        return git

    def test_one_thread_nests_it_and_another_thread_waits_for_it(self):
        inner, other = threading.Event(), threading.Event()
        def nested():                   # a hold inside a hold of the same thread never waits for itself
            with SL.scratch_work(), SL.scratch_work():
                inner.set()
        def take():
            with SL.scratch_work():
                other.set()
        threading.Thread(target=nested, daemon=True).start()
        self.assertTrue(inner.wait(5), "re-entrant within one thread")
        with SL.scratch_work():
            with SL.scratch_work():
                pass
            self.assertTrue(self.held(), "the inner exit keeps the outer hold")
            t = threading.Thread(target=take, daemon=True)
            t.start()
            self.assertFalse(other.wait(0.5), "another thread waits while it is held")
        self.assertTrue(other.wait(5))
        t.join(5)
        self.assertFalse(self.held())

    def test_merge_chain_holds_it_from_the_reset_to_the_last_merge(self):
        facts = {"headRepositoryOwner": {"login": "o"}, "headRefName": "b", "title": "t"}
        with mock.patch.multiple(SL, ensure_scratch=mock.Mock(), reset_scratch=self.step("reset"),
                                 pr_facts=mock.Mock(return_value=facts),
                                 git=self.git(["b0", "m1", "m1", "m1", "m2", "m2"])):
            steps, conflict = SL.merge_chain("base", [(1, "h1"), (2, "h2")])
        self.assertEqual(([s["merge_sha"] for s in steps], conflict), (["m1", "m2"], None))
        self.assertEqual([x for x, _ in self.seen][:2], ["reset", "checkout -q"])
        self.assertEqual([x for x, _ in self.seen].count("merge --no-ff"), 2)
        self.assertTrue(all(h for _, h in self.seen), self.seen)
        self.assertFalse(self.held(), "released once the chain returns")

    def test_the_pure_sync_recompute_holds_it_until_the_scratch_repo_is_put_back(self):
        with mock.patch.multiple(SL, git=self.git(), _fetch_parents=mock.Mock(), reset_scratch=self.step("reset")):
            self.assertEqual(SL.sync_merge_why("s" * 40, [P0, P1]), ("", False))
        names = [x for x, _ in self.seen]
        first, last = names.index("rev-parse HEAD"), len(names) - 1 - names[::-1].index("checkout -q")
        self.assertEqual(names[first:last + 1], ["rev-parse HEAD", "reset", "checkout -q", "merge --no-ff",
                                                 "write-tree", "merge --abort", "checkout -q"])
        self.assertTrue(all(h for _, h in self.seen[first:last + 1]), self.seen)
        self.assertFalse(self.held())

    def test_a_regen_sync_holds_it_to_the_commit_then_pushes_that_commit_by_sha(self):
        pcm = mock.Mock()
        pcm.review_ok.return_value = True
        facts = {"headRefName": "feature", "isCrossRepository": False}
        with mock.patch.multiple(SL, pr_facts=mock.Mock(return_value=facts), ensure_scratch=mock.Mock(),
                                 fetch_heads=mock.Mock(), regen_sync_commit=self.step("commit", (SYNC, "")),
                                 git=mock.Mock(side_effect=lambda *a, **k: self.seen.append((a, self.held()))
                                               or (0, "", "")),
                                 wait_for_synced_head=mock.Mock(return_value=SYNC), pc=mock.Mock(return_value=pcm)):
            got = SL.regen_sync_head({"pr": 5, "head": "h" * 40}, "e" * 40)
        self.assertEqual(got, (SYNC, ""))
        self.assertEqual(self.seen, [("commit", True), (("push", "origin", f"{SYNC}:refs/heads/feature"), False)],
                         "the push names the commit: the scratch repo's HEAD is shared again once released")


if __name__ == "__main__":
    unittest.main()
