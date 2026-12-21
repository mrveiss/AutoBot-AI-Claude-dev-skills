"""pr-coordinator: slot kept until merge (owner 2026-11-28), unpark only (AutoBot-AI#20825, owner 2026-11-28), start-CI vs advisory runs."""
import importlib.machinery, importlib.util, json, os, shutil, subprocess, unittest
from unittest import mock
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_sp", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_sp", loader))
loader.exec_module(PC)
PC.PER_PR_CI = True   # these tests drive the per-PR CI paths: switch on (owner 2026-12-09 default is off)
HEAD = "b" * 40


class FakeR:
    def __init__(self, pr_holds=(), ttl=7200): self.pr_holds, self._ttl = set(pr_holds), ttl
    def exists(self, k): return k in {f"lg:hold:pr:{n}" for n in self.pr_holds}
    def ttl(self, k): return self._ttl


def pr(n, draft=False, parked=False):
    return {"number": n, "isDraft": draft, "headRefOid": HEAD, "labels": {"nodes": [{"name": "ci-parked"}] if parked else []}, "body": PROOF_BODY, "createdAt": "2026-11-28T00:00:00Z"}


class Base(unittest.TestCase):
    fail = ()   # substrings of gh commands that return rc 1

    def setUp(self):
        self.calls = []
        self._sh, self._rc, self._dry, self._cs = PC.sh, PC.sh_rc, PC.DRY, PC.cutover_state
        self.cut = False
        PC.cutover_state = lambda: self.cut
        PC.sh = lambda *a, **k: self.calls.append(a) or ""
        PC.sh_rc = self._fake_rc
        PC.DRY = False
        self.addCleanup(lambda: (setattr(PC, "sh", self._sh), setattr(PC, "sh_rc", self._rc), setattr(PC, "DRY", self._dry), setattr(PC, "cutover_state", self._cs)))

    def _fake_rc(self, *a):
        self.calls.append(a)
        return (1, "", "boom") if any(f in " ".join(a) for f in self.fail) else (0, "", "")


class KeptSlots(Base):
    HELD = {1: {"by": PC.ME}, 2: {"by": PC.ME}, 3: {"by": "other"}}

    def test_kept_while_open_even_when_red_or_conflicting(self):
        self.assertEqual(PC.kept_slots(self.HELD, {1, 2, 3}, FakeR()), [1, 2])

    def test_freed_by_close_or_merge(self):
        self.assertEqual(PC.kept_slots(self.HELD, {2, 3}, FakeR()), [2])

    def test_freed_by_ledger_hold(self):
        self.assertEqual(PC.kept_slots(self.HELD, {1, 2}, FakeR(pr_holds=[1])), [2])

    def test_ttl_rearmed_only_when_low(self):
        PC.kept_slots(self.HELD, {1}, FakeR(ttl=100))
        self.assertTrue(any("ci-slot:1" in c and "hold" in c for c in self.calls))
        self.calls.clear()
        PC.kept_slots(self.HELD, {1}, FakeR(ttl=7200))
        self.assertEqual(self.calls, [])

    def test_rearm_keeps_original_reason(self):   # #112
        held = {1: {"by": PC.ME, "reason": "owner priority"}, 2: {"by": PC.ME}}
        PC.kept_slots(held, {1, 2}, FakeR(ttl=100))
        self.assertIn("owner priority", next(c for c in self.calls if "ci-slot:1" in c))
        self.assertIn(PC.SLOT_REASON, next(c for c in self.calls if "ci-slot:2" in c))


class KeptSlotReleases(Base):
    HELD = {1: {"by": PC.ME}, 2: {"by": PC.ME}}

    def test_release_set_frees_only_those(self):
        self.assertEqual(PC.kept_slots(self.HELD, {1, 2}, FakeR(), release={1}), [2])

    def test_red_conflict_awaiting_are_not_releases(self):
        self.assertEqual(PC.kept_slots(self.HELD, {1, 2}, FakeR(), release=set()), [1, 2])


class StuckSlot(Base):
    def prs(self): return [dict(pr(1), red=["x"], owner="o", alive="a", headRefName="b", title="t")]

    def test_pages_once_after_threshold(self):
        seen, att, log = {}, [], []
        PC.stuck_slot_pages(self.prs(), [1], seen, log, att, now=1000)
        self.assertEqual(att, [])
        later = 1000 + PC.STUCK_SLOT_SECS + 1
        PC.stuck_slot_pages(self.prs(), [1], seen, log, att, now=later)
        PC.stuck_slot_pages(self.prs(), [1], seen, log, att, now=later + 60)
        self.assertEqual([a["kind"] for a in att], ["slot-stuck"])

    def test_recovery_clears_clock(self):
        seen = {}
        PC.stuck_slot_pages(self.prs(), [1], seen, [], [], now=1000)
        PC.stuck_slot_pages([pr(1)], [1], seen, [], [], now=2000)
        self.assertNotIn("1:slot-stuck-since", seen)


class ParkFailures(Base):
    def test_unpark_keeps_label_when_ready_fails(self):
        self.fail, log = ("pr ready 1",), []
        failed = PC.unpark_phase([pr(1, draft=True, parked=True)], [1], log, {}, [])
        self.assertEqual(failed, {1})
        self.assertFalse([c for c in self.calls if "--remove-label" in c])
        self.assertTrue(any("gh pr ready failed" in l for l in log))

    def test_unpark_ready_before_label_removal_and_marks_unparked(self):
        p = pr(1, draft=True, parked=True)
        PC.unpark_phase([p], [1], [], {}, [])
        flat = [" ".join(c) for c in self.calls]
        self.assertLess(next(i for i, c in enumerate(flat) if "pr ready 1" in c), next(i for i, c in enumerate(flat) if "--remove-label" in c))
        self.assertTrue(p["unparked"])

    def test_remove_label_failure_surfaces(self):
        self.fail, log = ("--remove-label",), []
        PC.unpark_phase([pr(1, draft=True, parked=True)], [1], log, {}, [])
        self.assertTrue(any("remove label failed" in l for l in log))



class ApproveForkRuns(Base):
    rc_list = (0, "11\n12\n", "")

    def _fake_rc(self, *a):
        self.calls.append(a)
        if "--paginate" in a:
            return self.rc_list
        return (1, "", "boom") if any(f in " ".join(a) for f in self.fail) else (0, "", "")

    def run_approve(self):
        seen, log, att = {}, [], []
        PC.approve_fork_runs(5, pr(5), seen, log, att)
        return seen, log, att

    def test_list_failure_stays_unseen_and_pages(self):
        self.rc_list = (1, "", "api down")
        seen, log, att = self.run_approve()
        self.assertEqual(seen, {})
        self.assertEqual(att[0]["kind"], "gh-failed")
        self.assertFalse([c for c in self.calls if "POST" in c])

    def test_approve_failure_stays_unseen(self):
        self.fail = ("runs/12/approve",)
        seen, log, att = self.run_approve()
        self.assertEqual(seen, {})
        self.assertTrue(any("approve run 12 failed" in l for l in log))

    def test_full_success_marks_seen(self):
        seen, _, att = self.run_approve()
        self.assertEqual(list(seen), [f"5:fork-approved:{HEAD}"])
        self.assertEqual(att, [])
        self.assertTrue(any("--paginate" in c for c in self.calls))


class FetchParkedDetails(Base):
    def test_parked_draft_gets_details_author_draft_does_not(self):
        base = {"updatedAt": "t", "mergeable": "MERGEABLE", "changedFiles": 1}
        nodes = [dict(pr(1, draft=True, parked=True), **base), dict(pr(2, draft=True), **base)]
        asked = []
        def gql(q, **v):
            if "pullRequests(" in q:
                return {"repository": {"pullRequests": {"nodes": nodes, "pageInfo": {"hasNextPage": False}}}}
            asked.append(q)
            return {"repository": {"p1": {"reviewThreads": {"nodes": [{"x": 1}]}}}}
        old, PC.gql, dry = PC.gql, gql, PC.DRY
        PC.DRY = True
        self.addCleanup(lambda: (setattr(PC, "gql", old), setattr(PC, "DRY", dry)))
        out = PC.fetch_prs()
        self.assertEqual(len(asked), 1)
        self.assertIn("p1:", asked[0])
        self.assertNotIn("p2:", asked[0])
        self.assertEqual(out[0]["reviewThreads"]["nodes"], [{"x": 1}])


class UnparkedSkipsStartCi(Base):
    def test_unparked_pr_not_started(self):
        started = []
        os.environ["PR_COORDINATOR_DISPATCH"] = "0"
        self.addCleanup(os.environ.pop, "PR_COORDINATOR_DISPATCH", None)
        old = PC.start_ci_or_report
        PC.start_ci_or_report = lambda *a: started.append(a)
        self.addCleanup(lambda: setattr(PC, "start_ci_or_report", old))
        PC.sh = lambda *a, **k: "WAIT" if "ci-gate" in a[0] else ""
        PC.slot_ci_phase(5, {"number": 5, "headRefOid": HEAD, "unparked": True}, False, {}, [], [])
        self.assertEqual(started, [])
        PC.slot_ci_phase(5, {"number": 5, "headRefOid": HEAD}, False, {}, [], [])
        self.assertEqual(len(started), 1)


class Unpark(Base):
    def setUp(self):
        super().setUp()

    def flat(self):
        return [" ".join(c) for c in self.calls]

    def test_before_cutover_parks_non_slot_ready_pr_only(self):
        log = []
        PC.unpark_phase([pr(1), pr(2), pr(3, draft=True), pr(4, draft=True, parked=True)], [1], log)
        flat = self.flat()
        self.assertEqual([c for c in flat if "--undo" in c], ["gh pr ready --undo 2 --repo " + PC.REPO])
        self.assertTrue(any("--add-label ci-parked" in c and " 2 " in c for c in flat))
        self.assertTrue(any(l.startswith("park #2") for l in log))

    def test_after_cutover_never_parks(self):
        self.cut = True
        PC.unpark_phase([pr(1), pr(2), pr(3, draft=True)], [1], [])
        self.assertEqual(self.calls, [])

    def test_unreadable_cutover_does_nothing(self):
        self.cut = None
        PC.unpark_phase([pr(2), pr(5, draft=True, parked=True)], [], [])
        self.assertEqual(self.calls, [])

    def test_park_labels_before_undo(self):
        PC.unpark_phase([pr(2)], [], [])
        flat = self.flat()
        self.assertLess(next(i for i, c in enumerate(flat) if "--add-label" in c), next(i for i, c in enumerate(flat) if "--undo" in c))

    def test_label_failure_skips_undo_and_surfaces(self):
        self.fail, log, att = ("--add-label",), [], []
        PC.unpark_phase([pr(2)], [], log, {}, att)
        self.assertFalse([c for c in self.calls if "--undo" in c])
        self.assertTrue(any(l.startswith("ATTENTION #2 add label") for l in log))
        self.assertEqual(att[0]["kind"], "gh-failed")

    def test_label_create_failure_skips_park(self):
        self.fail, log = ("label create",), []
        PC.unpark_phase([pr(2)], [], log, {}, [])
        self.assertFalse([c for c in self.calls if "--add-label" in c or "--undo" in c])
        self.assertTrue(any("label create failed" in l for l in log))

    def test_undo_failure_surfaces(self):
        self.fail, log = ("--undo",), []
        PC.unpark_phase([pr(2)], [], log, {}, [])
        self.assertTrue(any("gh pr ready --undo failed" in l for l in log))

    def test_parked_ready_pr_is_redrafted_without_relabel(self):
        PC.unpark_phase([pr(2, parked=True)], [], [], {}, [])
        self.assertFalse([c for c in self.calls if "--add-label" in c])
        self.assertEqual(len([c for c in self.calls if "--undo" in c]), 1)

    def test_unparks_admitted_labelled_pr(self):
        PC.unpark_phase([pr(1, draft=True, parked=True), pr(2, draft=True)], [1, 2], [])
        self.assertIn(("gh", "pr", "ready", "1", "--repo", PC.REPO), self.calls)
        self.assertTrue(any("--remove-label" in c and "ci-parked" in c for c in self.calls))
        self.assertFalse([c for c in self.calls if c[:4] == ("gh", "pr", "ready", "2")])   # author's draft untouched

    def test_after_cutover_release_promotion_is_unparked_like_any_other(self):
        self.cut = True   # owner 2026-11-30: a promotion is merged by the coordinator, so it must not stay a draft
        PC.unpark_phase([dict(pr(19456, draft=True, parked=True), baseRefName="release")], [], [])
        self.assertIn(("gh", "pr", "ready", "19456", "--repo", PC.REPO), self.calls)

    def test_before_cutover_release_promotion_is_never_parked(self):
        PC.unpark_phase([dict(pr(19456), baseRefName="release")], [], [])
        self.assertEqual([c for c in self.flat() if "--undo" in c or "--add-label" in c], [])

    def test_before_cutover_release_promotion_that_is_parked_is_unparked(self):
        PC.unpark_phase([dict(pr(19456, draft=True, parked=True), baseRefName="release")], [], [])
        self.assertIn(("gh", "pr", "ready", "19456", "--repo", PC.REPO), self.calls)

    def test_before_cutover_fork_pr_outside_slot_is_parked(self):
        fork = dict(pr(8), isCrossRepository=True)
        PC.unpark_phase([fork], [], [])
        flat = self.flat()
        self.assertEqual([c for c in flat if "--undo" in c], ["gh pr ready --undo 8 --repo " + PC.REPO])
        self.assertTrue(any("--add-label ci-parked" in c and " 8 " in c for c in flat))

    def test_park_and_unpark_same_tick_in_order_without_flapping(self):
        prs = [pr(1), pr(2, draft=True, parked=True)]   # 1 lost its slot, 2 was admitted
        PC.unpark_phase(prs, [2], [])
        flat = self.flat()
        label1 = next(i for i, c in enumerate(flat) if "--add-label" in c and " 1 " in c)
        undo1 = next(i for i, c in enumerate(flat) if "--undo 1 " in c)
        ready2 = next(i for i, c in enumerate(flat) if c.startswith("gh pr ready 2 "))
        self.assertLess(label1, undo1)
        self.assertLess(undo1, ready2)
        self.assertEqual(len([c for c in flat if " 1 " in c and ("--undo" in c or "--add-label" in c)]), 2)
        self.assertEqual(len([c for c in flat if c.startswith("gh pr ready 2 ")]), 1)
        self.assertFalse([c for c in flat if "--add-label" in c and " 2 " in c or "--undo 2 " in c])

    def test_dry_only_logs(self):
        PC.DRY, log = True, []
        PC.unpark_phase([pr(1), pr(2, draft=True, parked=True)], [2], log)
        self.assertEqual(self.calls, [])
        self.assertEqual([l.split()[0] for l in log], ["park", "unpark"])


@unittest.skipUnless(shutil.which("jq"), "jq not installed")
class StartCiIgnoresAdvisory(Base):
    def count(self, runs):
        jq = []
        def sh(*a, **k):
            if a[:2] == ("gh", "api") and "--jq" in a and "actions/runs" in a[2]:
                jq.append(a[a.index("--jq") + 1])
                return subprocess.run(["jq", jq[0]], input=json.dumps({"workflow_runs": runs}), capture_output=True,
                                      text=True).stdout.strip()
            return "[skip ci] x" if "/commits/" in " ".join(a) else ""
        PC.sh = sh
        p = {"number": 8, "headRefOid": HEAD, "total": 1, "owner": "o", "alive": "a", "headRefName": "f", "title": "t"}
        log = []
        PC.start_ci_or_report(8, p, "#8 " + HEAD[:9] + " WAIT", {}, log, [])
        return log

    def test_live_preboard_run_does_not_block_start(self):
        self.assertTrue(any("start-ci #8" in l for l in self.count([{"name": PC.PREBOARD_LANE_NAME, "status": "in_progress"}])))

    def test_live_suite_run_still_blocks_start(self):
        self.assertEqual(self.count([{"name": "Python Suite", "status": "queued"}]), [])

PROOF_BODY = ("## Requirement proofs\n\n| AC | Precondition | Postcondition | Establishing lines | Argument | Reviewer |\n"
              "|---|---|---|---|---|---|\n| AC1 | x | y | a.py:1 | z | reviewer: holds |\n")


class AdmissionOrder(unittest.TestCase):
    """Owner 2026-11-28: land all PRs in arrival order. A parked draft's red is by design, not evidence."""

    class R:
        def hgetall(self, k): return {}
        def exists(self, k): return False
        def hget(self, k, f): return ""

    def mk(self, n, parked=False, branch="issue-x", author="mrveiss"):
        return {"number": n, "isDraft": parked, "headRefOid": HEAD, "headRefName": branch, "mergeable": "MERGEABLE",
                "changedFiles": 1, "awaiting": False, "isCrossRepository": False, "author": {"login": author},
                "labels": {"nodes": [{"name": "ci-parked"}] if parked else []}, "body": PROOF_BODY, "createdAt": "2026-11-28T00:00:00Z"}

    approved = True

    def why(self, p, red=("python-suite",), seen=()):
        with mock.patch.object(PC, "review_ok", lambda n, p, rv=None: self.approved):
            return PC.admission_why(p, self.R(), list(red), {}, {p["number"]}, dict.fromkeys(seen, 1))

    def test_unapproved_head_gets_no_slot(self):
        """Owner 2026-12-06: no slot (so no CI) before the ledger review approves this head."""
        self.approved = False
        self.assertEqual(self.why(self.mk(60), red=()), PC.REVIEW_STALE_WHY)

    def test_parked_draft_with_red_is_eligible_in_arrival_order(self):
        prs = sorted([self.mk(30), self.mk(10, parked=True), self.mk(20, parked=True)], key=PC.admission_key)
        red = {10: ["a"], 20: ["b"], 30: []}
        got = [p["number"] for p in prs if not self.why(p, red[p["number"]])]
        self.assertEqual(got, [10, 20, 30])

    def test_parked_draft_red_paged_at_head_still_eligible(self):
        self.assertEqual(self.why(self.mk(10, parked=True), seen=[f"10:red:{HEAD}"]), "")

    def test_parked_draft_keeps_other_exclusions(self):
        p = self.mk(10, parked=True); p["mergeable"] = "CONFLICTING"
        self.assertEqual(self.why(p), "conflicts with main")
        p = self.mk(11, parked=True); p["changedFiles"] = 0
        self.assertEqual(self.why(p), "empty diff vs main")

    def test_non_parked_red_still_excluded(self):
        self.assertEqual(self.why(self.mk(10)), "red")
        # #61: a cleared red is not sticky
        self.assertEqual(self.why(self.mk(11), red=(), seen=[f"11:red:{HEAD}"]), "")

    def test_plain_draft_still_excluded(self):
        p = self.mk(10); p["isDraft"] = True
        self.assertEqual(self.why(p), "draft")

    def test_dependabot_eligible_like_any_external_pr(self):
        p = self.mk(40, branch="dependabot/npm/x", author="dependabot[bot]")
        self.assertTrue(PC.is_external(p))   # approval gate applies in slot_land_phase
        self.assertEqual(self.why(p, red=()), "")
        self.assertEqual(self.why(p), "red")

    def test_proofless_pr_not_admitted_attention_once_per_head(self):
        PC.head_is_exempt = lambda p: False
        for author, branch in (("mrveiss", "issue-x"), ("dependabot[bot]", "dependabot/npm/x")):
            p = self.mk(50, branch=branch, author=author); p["body"] = "no table"
            seen, log, att = {}, [], []
            self.assertEqual(self.why(p, red=(), seen=seen), PC.PROOF_WHY)
            for _ in range(2):
                PC.proof_blocked(p, seen, log, att)
            self.assertEqual([a["kind"] for a in att], ["proof-missing"])

    def test_valid_proof_pr_admitted(self):
        self.assertEqual(self.why(self.mk(51), red=()), "")

    def test_release_promotion_is_a_base_rule_not_a_pr_number(self):
        rel = dict(self.mk(40000), baseRefName="release")
        self.assertIn("release promotion", self.why(rel, red=()))
        self.assertEqual(self.why(dict(self.mk(19456), baseRefName="main"), red=()), "")   # the old number means nothing now

    def test_release_promotion_sorts_after_every_other_pr(self):
        prs = sorted([dict(self.mk(5), baseRefName="release"), self.mk(30), self.mk(10)], key=PC.admission_key)
        self.assertEqual([p["number"] for p in prs], [10, 30, 5])

    def test_unblocker_admitted_first_even_parked_and_red(self):
        prs = sorted([self.mk(22176, parked=True), self.mk(22380, parked=True)], key=PC.admission_key)
        elig = [p["number"] for p in prs if not self.why(p)]
        self.assertEqual(PC.unblocker_first(elig, {22380}), [22380, 22176])


if __name__ == "__main__":
    unittest.main()
