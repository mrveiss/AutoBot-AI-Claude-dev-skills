"""stack-land --plan/--build: a behind member is synced with update-branch, a conflicting one is dropped, a fork is
refused, and the approve is carried across the sync merge (review_ok -> try_carry -> `ledger carry`)."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_sync", "stack-land")
OLD, NEW, MAIN = "a" * 40, "b" * 40, "c" * 40
PARENTS = f"{OLD},{MAIN}"


class FakePC:
    def __init__(self, behind, put=(0, "", ""), approve=True):
        self.behind, self.put, self.approve, self.calls, self.heads = dict(behind), put, approve, [], [OLD]
    def _compare_ahead(self, head, seen=None, strict=False): return self.behind.get(head, 0)
    def sh_rc(self, *a, **kw):
        self.calls.append(a)
        if self.put[0] == 0:
            self.heads.append(NEW)
        return self.put
    def sh(self, *a): return self.heads[-1]
    def _carry_after_sync(self, n, old): self.calls.append(("carry", n, old))
    def review_ok(self, n, p): self.calls.append(("review_ok", p["headRefOid"])); return self.approve


def run(pcm, facts=None, n=7, head=OLD):
    with mock.patch.object(SL, "pc", return_value=pcm), \
            mock.patch.object(SL, "pr_facts", return_value=facts or {"isCrossRepository": False}), \
            mock.patch.object(SL.time, "sleep"):
        return SL.sync_member(n, head, facts or {"isCrossRepository": False})


class Sync(unittest.TestCase):
    def test_up_to_date_member_is_untouched(self):
        pcm = FakePC({})
        self.assertEqual(run(pcm), (OLD, ""))
        self.assertEqual(pcm.calls, [])

    def test_behind_member_is_synced_and_approve_carried(self):
        pcm = FakePC({OLD: 5})
        self.assertEqual(run(pcm), (NEW, ""))
        put = pcm.calls[0]
        self.assertEqual(put[:4], ("gh", "api", "-X", "PUT"))
        self.assertIn("pulls/7/update-branch", put[4])
        self.assertIn(f"expected_head_sha={OLD}", put)
        self.assertIn(("carry", 7, OLD), pcm.calls)
        self.assertIn(("review_ok", NEW), pcm.calls)

    def test_conflict_is_refused_with_the_owner_wording(self):
        pcm = FakePC({OLD: 5}, put=(1, "", "gh: Merge conflict between base and head (HTTP 422)"))
        new, why = run(pcm)
        self.assertEqual(new, "")
        self.assertIn("conflicts with main (needs a manual merge + generated-file regen)", why)

    def test_conflict_word_without_409_422_status_is_a_plain_failure(self):
        new, why = run(FakePC({OLD: 5}, put=(1, "", "gh: conflict in the message (HTTP 500)")))
        self.assertTrue(why.startswith("update-branch failed"))

    def test_409_is_a_conflict_refusal(self):
        new, why = run(FakePC({OLD: 5}, put=(1, "", "gh: Conflict (HTTP 409)")))
        self.assertIn("conflicts with main", why)

    def test_unreadable_compare_is_refused(self):
        pcm = FakePC({OLD: None})
        new, why = run(pcm)
        self.assertEqual(new, "")
        self.assertIn("unreadable", why)
        self.assertEqual(pcm.calls, [])

    def test_unreadable_compare_while_waiting_is_not_synced(self):
        pcm = FakePC({OLD: 5, NEW: None})
        with mock.patch.object(SL, "SYNC_WAIT", -1):
            new, why = run(pcm)
        self.assertEqual(new, "")
        self.assertIn("did not move", why)

    def test_fork_behind_main_is_refused(self):
        pcm = FakePC({OLD: 5})
        new, why = run(pcm, {"isCrossRepository": True})
        self.assertEqual(new, "")
        self.assertIn("fork head", why)
        self.assertEqual(pcm.calls, [])

    def test_approve_not_carried_refuses(self):
        new, why = run(FakePC({OLD: 5}, approve=False))
        self.assertEqual(new, "")
        self.assertIn("approve did not carry", why)

    def test_head_never_moving_times_out(self):
        pcm = FakePC({OLD: 5})
        pcm.sh_rc = lambda *a, **kw: (0, "", "")          # PUT accepted, head stays
        with mock.patch.object(SL, "SYNC_WAIT", -1):
            new, why = run(pcm)
        self.assertEqual(new, "")
        self.assertIn("did not move", why)


MID = "d" * 40
STALE = "gh: expected head sha didn't match current head ref. (HTTP 422)"


class HeadRace(unittest.TestCase):
    """#213: a head moved mid-build (the auto-sync bot merged main) is re-read, never reported as a conflict."""
    def race(self, rows, files=("a.py", "a.py"), behind_mid=0, pure=True, second_put=(0, "", ""), fetched=True):
        self.order = order = []
        pcm = FakePC({OLD: 5, MID: behind_mid})
        puts = []
        def sh_rc(*a, **kw):
            puts.append(a)
            if len(puts) == 1:
                pcm.heads.append(MID)
                return 1, "", STALE
            if not second_put[0]:
                pcm.heads.append(NEW)
            return second_put
        pcm.sh_rc = sh_rc
        seq = iter(files)
        def gh_api(path, *extra):
            if "compare/main" in path:
                return 0, next(seq), ""
            return 0, "\n".join("\t".join(r) for r in rows), ""
        def fetch(n, new):
            order.append("fetch")
            return fetched
        def pure_check(*a):
            order.append("pure")
            return pure
        with mock.patch.object(SL, "gh_api", gh_api), mock.patch.object(SL, "pure_sync_merge", pure_check), \
                mock.patch.object(SL, "fetch_moved_head", fetch):
            new, why = run(pcm)
        return new, why, puts, pcm

    def test_bot_only_head_move_retries_once_and_carries(self):
        new, why, puts, pcm = self.race([(MID, SL.BOT, SL.BOT, f"{OLD},{MAIN}")], behind_mid=3)
        self.assertEqual((new, why), (NEW, ""))
        self.assertEqual(len(puts), 2)
        self.assertIn(f"expected_head_sha={MID}", puts[1])
        self.assertIn(("review_ok", NEW), pcm.calls)

    def test_bot_sync_that_already_caught_up_needs_no_retry(self):
        new, why, puts, pcm = self.race([(MID, SL.BOT, SL.BOT, f"{OLD},{MAIN}")])
        self.assertEqual(len(puts), 1)
        self.assertEqual(why, "")
        self.assertIn(("carry", 7, OLD), pcm.calls)

    def test_non_bot_head_move_is_refused_as_head_moved(self):
        new, why, puts, _ = self.race([(MID, "someone", "someone", f"{OLD},{MAIN}")])
        self.assertEqual(new, "")
        self.assertEqual(why, f"head moved during build: {OLD[:9]} -> {MID[:9]} by someone")
        self.assertNotIn("conflict", why)
        self.assertEqual(len(puts), 1)

    def test_bot_move_with_conflict_hunks_or_changed_files_is_refused(self):
        row = [(MID, SL.BOT, SL.BOT, f"{OLD},{MAIN}")]
        self.assertIn("head moved", self.race(row, pure=False)[1])
        self.assertIn("head moved", self.race(row, files=("a.py", "a.py,b.py"))[1])

    def test_second_put_failure_is_not_retried_again_nor_a_conflict(self):
        new, why, puts, _ = self.race([(MID, SL.BOT, SL.BOT, f"{OLD},{MAIN}")], behind_mid=3,
                                      second_put=(1, "", STALE))
        self.assertEqual(len(puts), 2)
        self.assertNotIn("conflicts with main", why)
        self.assertIn("rejected", why)

    def test_moved_head_is_fetched_before_pure_sync_merge_reads_it(self):
        self.race([(MID, SL.BOT, SL.BOT, f"{OLD},{MAIN}")])
        self.assertEqual(self.order, ["fetch", "pure"])

    def test_unfetchable_moved_head_is_refused_without_the_merge_check(self):
        new, why, _, _ = self.race([(MID, SL.BOT, SL.BOT, f"{OLD},{MAIN}")], fetched=False)
        self.assertIn("head moved", why)
        self.assertEqual(self.order, ["fetch"])

    def test_fetch_moved_head_requires_the_ref_to_equal_the_verified_head(self):
        with mock.patch.object(SL, "git", side_effect=[(0, "", ""), (0, MID, "")]):
            self.assertTrue(SL.fetch_moved_head(7, MID))
        with mock.patch.object(SL, "git", side_effect=[(0, "", ""), (0, NEW, "")]):
            self.assertFalse(SL.fetch_moved_head(7, MID))
        with mock.patch.object(SL, "git", side_effect=[(1, "", "boom")]):
            self.assertFalse(SL.fetch_moved_head(7, MID))

    def test_a_422_without_a_conflict_is_never_reported_as_one(self):
        self.assertNotIn("conflicts with main", SL.update_branch_refusal(1, "", STALE))


class Members(unittest.TestCase):
    def test_conflicting_member_dropped_rest_built(self):
        def sm(n, head, f): return ("", "conflicts with main (x)") if n == 2 else (head, "")
        with mock.patch.object(SL, "sync_member", side_effect=sm), \
                mock.patch.object(SL, "pr_facts", return_value={}), mock.patch("builtins.print") as pr:
            out = SL.sync_members([(1, "h1"), (2, "h2"), (3, "h3")])
        self.assertEqual(out, [(1, "h1"), (3, "h3")])
        pr.assert_any_call("REFUSED #2: conflicts with main (x)")

    def test_plan_reports_behind_member(self):
        f = {"headRefOid": OLD}
        with mock.patch.object(SL, "pr_facts", return_value=f), mock.patch.object(SL, "check_pr", return_value=[]), \
                mock.patch.object(SL, "behind_by", return_value=5), mock.patch("builtins.print") as pr:
            ok, stop = SL.plan_prs([7], 8)
        self.assertEqual(ok, [(7, OLD)])
        self.assertIn("behind main 5: synced at build", pr.call_args_list[0][0][0])


class ApproveCarriesUpdateBranchMerge(unittest.TestCase):
    """The REAL pr-coordinator carry: an update-branch merge commit (parents: approved head, a main commit) carries."""
    def test_update_branch_merge_carries_the_approve(self):
        pc = load("pc_sync", "pr-coordinator")
        rv = {"review_verdict": "approve", "review_sha": OLD}
        recorded = []
        with mock.patch.object(pc, "_redis") as red, \
                mock.patch.object(pc, "sh"), \
                mock.patch.object(pc, "_fetch_commit", return_value=True), \
                mock.patch.object(pc, "merges_only_main", return_value=True), \
                mock.patch.object(pc, "_merge_diff", return_value="same-diff"), \
                mock.patch.object(pc, "sh_rc", side_effect=lambda *a, **kw: (
                    (0, f"{OLD if a[2].endswith(OLD) else NEW}\t{'' if a[2].endswith(OLD) else PARENTS}\t0\ts", "") if a[1] == "api"
                    else recorded.append(a) or (0, "", ""))):
            pc._FACTS.update(d={}, dirty=False)
            red.return_value.hgetall.return_value = rv
            pc._REVIEW_MEMO.clear()
            self.assertTrue(pc.review_ok(7, {"headRefOid": NEW}))
        carry = [a for a in recorded if "carry" in a]
        self.assertTrue(carry and carry[0][-3:] == (OLD, NEW, MAIN))


class BotSyncOurs(unittest.TestCase):
    """stack_ours: a non-owner commit is ours only as a verified github-actions[bot] pure main-sync merge."""
    BOT = "github-actions[bot]"
    P0, P1 = "1" * 40, "2" * 40

    def ours_why(self, author, committer, parents, main_parents=(), tree_same=True, fetched=(), fetch_fails=False):
        """stack_ours_why([7]) for one commit. origin/main holds `main_parents`, and `fetched` too once fetched: the
        scratch repo's copy can predate the bot's sync (#359)."""
        row = "\t".join(["s" * 40, author, committer, ",".join(parents)])
        main, self.fetches = set(main_parents), 0
        def gh_api(path, *extra):
            if ".commits" in extra:
                return 0, "1", ""
            if "/commits" in path and ".[].author.login" in extra:
                return 0, author, ""
            if "/commits" in path:
                return 0, row, ""
            return 0, "mrveiss", ""
        def git(*a, **k):
            if a[0] == "merge-base": return (0 if a[2] in main else 1), "", ""
            if a[0] == "write-tree": return 0, "T1", ""
            if a[0] == "rev-parse": return 0, "T1" if tree_same else "T2", ""
            return 0, "", ""
        def fetch_main_once():
            self.fetches += 1
            if fetch_fails:
                raise OSError("fetch of origin/main failed")
            main.update(fetched)
        with mock.patch.object(SL, "gh_api", gh_api), mock.patch.object(SL, "git", git), \
                mock.patch.object(SL, "pr_facts", return_value={"isCrossRepository": False}), \
                mock.patch.object(SL, "reset_scratch"), \
                mock.patch.object(SL, "fetch_main_once", fetch_main_once):  # no GitHub read, no repo to reset or fetch
            return SL.stack_ours_why([7])

    def ours(self, *a, **k):
        return self.ours_why(*a, **k)[0]

    def test_pure_sync_bot_merge_is_ours(self):
        self.assertTrue(self.ours(self.BOT, self.BOT, [self.P0, self.P1], [self.P1]))
        self.assertEqual(self.fetches, 0, "a parent already on origin/main needs no fetch")

    def test_bot_commit_that_is_not_a_merge_is_not_ours(self):
        self.assertFalse(self.ours(self.BOT, self.BOT, [self.P0], [self.P0]))

    def test_bot_merge_with_no_parent_on_main_is_not_ours(self):
        """"No parent on origin/main" is a verdict only on the main just fetched (#359)."""
        ours, why, transient = self.ours_why(self.BOT, self.BOT, [self.P0, self.P1], [])
        self.assertEqual((ours, transient, self.fetches), (False, False, 1))
        self.assertIn("is not a pure main-sync merge", why)

    def test_a_scratch_main_older_than_the_sync_is_fetched_before_any_verdict(self):
        """The parent reached main after the scratch repo last fetched it: the merge is still a pure sync (#359)."""
        self.assertTrue(self.ours(self.BOT, self.BOT, [self.P0, self.P1], [], fetched=[self.P1]))
        self.assertEqual(self.fetches, 1)

    def test_a_failed_fetch_of_main_is_no_verdict(self):
        ours, why, transient = self.ours_why(self.BOT, self.BOT, [self.P0, self.P1], [], fetch_fails=True)
        self.assertEqual((ours, transient), (False, True), "never ours, and retried at the next build")
        self.assertIn("origin/main not fetched", why)

    def test_bot_merge_adding_changes_beyond_main_is_not_ours(self):
        self.assertFalse(self.ours(self.BOT, self.BOT, [self.P0, self.P1], [self.P1], tree_same=False))

    def test_third_party_author_is_not_ours(self):
        self.assertFalse(self.ours("someone", "someone", [self.P0, self.P1], [self.P1]))
        self.assertFalse(self.ours(self.BOT, "someone", [self.P0, self.P1], [self.P1]))


if __name__ == "__main__":
    unittest.main()
