"""pr-coordinator (#96): ledger-derived landing order, strict landing order, the review gate and the clean-merge
approve carry. gh/ledger calls are mocked; the carry diff check runs against a real throwaway git repo standing in for
the patch clone."""
import importlib.machinery, importlib.util, os, shutil, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_ll", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_ll", loader))
loader.exec_module(PC)
PC.PER_PR_CI = True   # these tests drive the per-PR CI paths: switch on (owner 2026-12-09 default is off)
D0 = "autobot-ai-d0"


class FakeR:
    def __init__(self, rv): self.rv = rv
    def hgetall(self, k): return dict(self.rv.get(int(k.rsplit(":", 1)[1]), {}))


def pr(n, head, owner=D0):
    return {"number": n, "headRefOid": head, "owner": owner, "why": "", "isDraft": False, "baseRefName": "main",
            "headRefName": f"issue-{n}"}


def approve(sha):
    return {"review_verdict": "approve", "review_sha": sha}


class LedgerOrder(unittest.TestCase):
    def test_approved_prs_of_every_owner_join_in_arrival_order(self):
        prs = [pr(30, "c" * 40), pr(10, "a" * 40), pr(20, "b" * 40), pr(5, "d" * 40, owner="someone")]
        r = FakeR({10: approve("a" * 9), 30: approve("c" * 40),
                   20: approve("e" * 40),                                  # approve for another head
                   5: approve("d" * 40)})                                  # another owner's: joins, earliest arrival
        self.assertEqual(PC.ledger_order(prs, r), [5, 10, 30])

    def test_non_d0_approved_pr_is_not_starved_behind_later_d0_prs(self):
        prs = [pr(50, "a" * 40), pr(40, "b" * 40, owner="external-dev"), pr(60, "c" * 40)]
        r = FakeR({50: approve("a" * 40), 40: approve("b" * 40), 60: approve("c" * 40)})
        order = PC.ledger_order(prs, r)
        self.assertEqual(order, [40, 50, 60])
        self.assertEqual(PC.land_order([60, 50, 40], order), [40, 50, 60])

    def test_blocked_and_carried(self):
        prs = [pr(1, "a" * 40), pr(2, "b" * 40)]
        r = FakeR({1: {"review_verdict": "blocked", "review_sha": "a" * 40},
                   2: {"review_verdict": "approve", "review_sha": "x" * 40, "carried_sha": "b" * 40}})
        self.assertEqual(PC.ledger_order(prs, r), [2])

    def test_order_phase_merges_file_order_first_then_ledger(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        (d / "order.json").write_text("[3]", encoding="utf-8")
        prs = [{"number": n, "why": ""} for n in (1, 2, 3)]
        ordered, order = PC.order_phase(prs, [1, 2, 3], d / "order.json", {}, set(), [], [], {}, ledger=[2, 3])
        self.assertEqual((order, ordered), ([3, 2], [3, 2]))

    def test_without_ledger_prs_existing_behaviour(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        prs = [{"number": n, "why": ""} for n in (1, 2)]
        self.assertEqual(PC.order_phase(prs, [1, 2], d / "none.json", {}, set(), [], [], {}), ([1, 2], []))


class StrictLandingOrder(unittest.TestCase):
    """Owner 2026-12-05: strict defined landing order, one by one. CI runs early on WIDTH slots; front lands."""
    def test_landing_blocked_while_any_earlier_slot_is_ahead(self):
        self.assertFalse(PC.landing_blocked(1, []))
        self.assertTrue(PC.landing_blocked(2, [1]))
        self.assertTrue(PC.landing_blocked(3, [1, 2]))

    def run_pass(self, slots, order=(), held=None, red_front=False, live=True, expired=False):
        """landing_pass over fake slot PRs; returns (ci-phase PRs, landed PRs, log)."""
        ci, landed, log = [], [], []
        pmap = {n: {"number": n, "headRefOid": f"{n:040d}", "awaiting": False} for n in slots}

        def ci_phase(n, p, blocked, seen, log_, att, skip_dispatch=False):
            ci.append(n)
            return red_front and n == min(slots)          # a red/running front PR ends its tick here

        patches = [mock.patch.object(PC, "slot_ci_phase", ci_phase),
                   mock.patch.object(PC, "slot_land_phase", lambda n, p, r, seen, log_, att: landed.append(n)),
                   mock.patch.object(PC, "proof_blocked", lambda *a: False),
                   mock.patch.object(PC, "review_gate_blocked", lambda *a: False),
                   mock.patch.object(PC, "preboard_advisory", lambda *a: None),
                   mock.patch.object(PC, "LOW_QUOTA", True)]
        for m in patches:
            m.start()
            self.addCleanup(m.stop)
        fake_r = mock.Mock(ttl=lambda k: -2 if expired else 3600)
        beat = "alive" if live else "no beat"
        patches_r = mock.patch.object(PC, "ledger_mod", lambda: mock.Mock(alive=lambda r, n: beat))
        patches_r.start()
        self.addCleanup(patches_r.stop)
        PC.landing_pass(slots, list(order), pmap, held or {}, set(), fake_r, {}, log, [])
        return ci, landed, log

    def test_green_slots_land_one_per_tick_front_only(self):
        ci, landed, log = self.run_pass([11, 12, 13])
        self.assertEqual(ci, [11, 12, 13])                 # everyone's CI phase still runs (early CI)
        self.assertEqual(landed, [11])                     # only the front may merge
        self.assertEqual(sum("strict order" in l for l in log), 2)

    def test_red_front_slot_blocks_every_later_landing(self):
        ci, landed, log = self.run_pass([11, 12, 13], red_front=True)
        self.assertEqual((ci, landed), ([11, 12, 13], []))
        self.assertTrue(all("behind #11" in l for l in log))

    def test_order_json_position_decides_the_front(self):
        _, landed, _ = self.run_pass([11, 12, 13], order=[13, 12])
        self.assertEqual(landed, [13])

    def test_live_foreign_earlier_slot_blocks_later_landing(self):
        ci, landed, _ = self.run_pass([11, 12], held={11: {"by": "someone-else"}})
        self.assertEqual((ci, landed), ([12], []))        # 11 is not driven by us, but it is ahead of 12

    def test_expired_foreign_hold_does_not_block(self):
        ci, landed, _ = self.run_pass([11, 12], held={11: {"by": "someone-else"}}, expired=True)
        self.assertEqual((ci, landed), ([12], [12]))

    def test_foreign_holder_session_gone_does_not_block(self):
        ci, landed, _ = self.run_pass([11, 12], held={11: {"by": "someone-else"}}, live=False)
        self.assertEqual((ci, landed), ([12], [12]))

    def test_foreign_slot_later_in_order_never_blocks(self):
        ci, landed, _ = self.run_pass([11, 12], held={12: {"by": "someone-else"}})
        self.assertEqual((ci, landed), ([11], [11]))

    def test_wait_is_logged_once_per_head_and_blocker(self):
        seen, log = {}, []
        p = {"headRefOid": "h" * 40}
        self.assertTrue(PC._land_wait(2, p, [1], seen, log))
        self.assertTrue(PC._land_wait(2, p, [1], seen, log))
        self.assertEqual(len(log), 1)
        self.assertFalse(PC._land_wait(1, p, [], seen, log))


class ReviewGate(unittest.TestCase):
    def setUp(self):
        for name in ("_redis", "review_ok", "_page_once"):
            m = mock.patch.object(PC, name)
            setattr(self, name, m.start())
            self.addCleanup(m.stop)
        self._redis.return_value.hgetall.return_value = {"review_sha": "a" * 40, "review_verdict": "approve"}
        self.p = pr(9, "b" * 40)

    def test_approved_head_is_not_blocked_and_pages_nothing(self):
        self.review_ok.return_value = True
        self.assertFalse(PC.review_gate_blocked(9, self.p, {}, []))
        self.assertFalse(self._page_once.called)

    def test_unapproved_head_is_blocked_with_one_review_stale_page(self):
        self.review_ok.return_value = False
        att = []
        self.assertTrue(PC.review_gate_blocked(9, self.p, {}, att))
        args, kw = self._page_once.call_args
        self.assertEqual((args[0], args[2], args[3]), (9, "review-stale", "b" * 40))
        self.assertEqual((kw["reviewed"], kw["verdict"]), ("a" * 40, "approve"))

    def test_admission_gives_no_slot_to_an_unreviewed_head(self):
        self.review_ok.return_value = False
        with mock.patch.object(PC, "proof_status", return_value=None):
            self.assertEqual(PC._gate_why(self.p, {}, {}), PC.REVIEW_STALE_WHY)
        self.review_ok.return_value = True
        with mock.patch.object(PC, "proof_status", return_value="x"):
            self.assertEqual(PC._gate_why(self.p, {}, {}), PC.PROOF_WHY)

    def test_stale_why_pages_through_admission_pages(self):
        p = dict(self.p, why=PC.REVIEW_STALE_WHY)
        with mock.patch.object(PC, "review_gate_blocked") as rgb:
            PC.admission_pages(p, {}, [], [])
        rgb.assert_called_once()

    def test_dispatch_cli_path_stops_at_the_review_gate(self):
        with mock.patch.object(PC, "proof_status", return_value=None), \
                mock.patch.object(PC, "review_gate_blocked", return_value=True), \
                mock.patch.object(PC, "dispatch_ci") as dc, mock.patch.object(PC, "_flush_seen_attention"):
            self.assertEqual(PC._dispatch_checked(9, self.p, {}, Path("/nonexistent"), [], []), 0)
        self.assertFalse(dc.called)


class Protected(unittest.TestCase):
    def test_stack_branches_of_this_repo_only(self):
        self.assertTrue(PC.is_protected("stack/20261207-1200", PC.REPO))
        self.assertTrue(PC.is_protected("stack/20261207-1200", ""))
        self.assertFalse(PC.is_protected("stack/20261207-1200", "someone/fork"))
        self.assertTrue(PC.is_protected("main", PC.REPO))
        self.assertFalse(PC.is_protected("main", "someone/fork"))
        self.assertFalse(PC.is_protected("issue-1-stack", PC.REPO))


class WidthDefault(unittest.TestCase):
    def test_width_is_four_when_the_env_var_is_unset(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("PR_COORDINATOR_WIDTH", None)
            ld = importlib.machinery.SourceFileLoader("pr_coordinator_w4", PATH)
            mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_w4", ld))
            ld.exec_module(mod)
        self.assertEqual(mod.WIDTH, 4)


def git(repo, *a):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t")
    cmd = ["git", "-C", str(repo), *a]
    return subprocess.run(cmd, check=True, capture_output=True, text=True, env=env).stdout.strip()


def commit(repo, name, text, msg):
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


LINES = "".join(f"line {i}\n" for i in range(1, 41))


class Carry(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo)
        git(self.repo, "init", "-q", "-b", "main")
        commit(self.repo, "a.txt", LINES, "base")
        commit(self.repo, "b.txt", "b\n", "base b")
        git(self.repo, "checkout", "-q", "-b", "pr")
        self.approved = commit(self.repo, "a.txt", LINES.replace("line 2\n", "PR line 2\n"), "pr")
        git(self.repo, "checkout", "-q", "main")
        self.main2 = commit(self.repo, "b.txt", "b\nmain change\n", "main moves")
        git(self.repo, "checkout", "-q", "pr")
        saved = {k: getattr(PC, k) for k in ("PATCH_GIT", "sh", "_fetch_commit", "merges_only_main", "sh_rc", "DRY")}
        self.addCleanup(lambda: [setattr(PC, k, v) for k, v in saved.items()])
        PC.PATCH_GIT, PC.DRY = self.repo / ".git", False
        PC._fetch_commit, PC.merges_only_main = (lambda *a, **k: True), (lambda o: True)
        self.carried = []
        PC.sh_rc = lambda *a: (0, self.fake_gh(*a), "") if a[1] == "api" else (self.carried.append(a) or (0, "", ""))
        self.parents = {}
        PC._FACTS.update(d={}, dirty=False)
        PC.sh = self.fake_gh

    def fake_gh(self, *a):
        """The commit-row read (sha, parents, nfiles, subject): an abbreviated review sha resolves to the full one."""
        sha = a[2].rsplit("/", 1)[1]
        full = self.approved if self.approved.startswith(sha) else sha
        return "\t".join([full, ",".join(self.parents.get(full, [])), "1", "s"])

    def merge(self, extra=False, main_tip=None):
        main_tip = main_tip or self.main2
        git(self.repo, "merge", "-q", "--no-ff", "-m", "sync", "main", *(["--no-commit"] if extra else []))
        if extra:
            (self.repo / "c.txt").write_text("sneaked in\n", encoding="utf-8")
            git(self.repo, "add", "c.txt")
            git(self.repo, "commit", "-q", "-m", "sync")
        head = git(self.repo, "rev-parse", "HEAD")
        self.parents[head] = [self.approved, main_tip]
        return head

    def test_clean_merge_carries_and_returns_main_parent(self):
        self.assertEqual(PC.clean_merge_carry(self.approved[:10], self.merge()), self.main2)

    def test_main_touching_the_same_file_in_another_region_is_still_a_clean_carry(self):
        git(self.repo, "checkout", "-q", "main")
        main3 = commit(self.repo, "a.txt", LINES.replace("line 39\n", "main line 39\n"), "main edits a.txt far away")
        git(self.repo, "checkout", "-q", "pr")
        head = self.merge(main_tip=main3)
        self.assertEqual(PC.clean_merge_carry(self.approved, head), main3)
        self.assertIn("main line 39", (self.repo / "a.txt").read_text(encoding="utf-8"))   # the merge did combine both

    def test_conflict_resolution_that_differs_from_the_approved_content_is_not_carried(self):
        git(self.repo, "checkout", "-q", "main")
        main3 = commit(self.repo, "a.txt", LINES.replace("line 2\n", "MAIN line 2\n"), "main edits the same line")
        git(self.repo, "checkout", "-q", "pr")
        merge = subprocess.run(["git", "-C", str(self.repo), "merge", "--no-ff", "-m", "sync", "main"],
                               capture_output=True, text=True)
        self.assertNotEqual(merge.returncode, 0, "the merge must conflict for this test to mean anything")
        (self.repo / "a.txt").write_text(LINES.replace("line 2\n", "RESOLVED line 2\n"), encoding="utf-8")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "sync (resolved)")
        head = git(self.repo, "rev-parse", "HEAD")
        self.parents[head] = [self.approved, main3]
        self.assertEqual(PC.clean_merge_carry(self.approved, head), "")

    def test_merge_with_extra_content_needs_a_fresh_review(self):
        self.assertEqual(PC.clean_merge_carry(self.approved, self.merge(extra=True)), "")

    def test_other_parent_shapes_are_refused(self):
        head = self.merge()
        self.parents[head] = [self.main2, self.approved]               # approved head is not the first parent
        self.assertEqual(PC.clean_merge_carry(self.approved, head), "")
        PC._FACTS.update(d={}, dirty=False)                            # a commit's parents never change: new shape, new facts
        self.parents[head] = [self.approved]                           # not a merge
        self.assertEqual(PC.clean_merge_carry(self.approved, head), "")
        PC._FACTS.update(d={}, dirty=False)
        self.parents[head] = [self.approved, self.main2]
        PC.merges_only_main = lambda o: False                          # second parent is not on main
        self.assertEqual(PC.clean_merge_carry(self.approved, head), "")

    def test_review_ok_records_a_carry_naming_both_parents(self):
        head = self.merge()
        rv = approve(self.approved[:9])
        self.assertTrue(PC.review_ok(1, {"headRefOid": head}, rv))
        ledger = str(PC.S / "ledger")
        self.assertEqual(self.carried, [(ledger, "--as", PC.ME, "carry", "1", self.approved[:9], head, self.main2)])

    def test_review_ok_uses_a_recorded_carry_without_gh(self):
        PC.sh = lambda *a: self.fail("no gh call expected")
        rv = {"review_verdict": "approve", "review_sha": "f" * 40, "carried_sha": "e" * 40}
        self.assertTrue(PC.review_ok(2, {"headRefOid": "e" * 40}, rv))

    def test_dirty_merge_is_not_approved(self):
        head = self.merge(extra=True)
        self.addCleanup(setattr, PC, "review_carries", PC.review_carries)
        PC.review_carries = lambda *a: False
        self.assertFalse(PC.review_ok(3, {"headRefOid": head}, approve(self.approved)))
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
