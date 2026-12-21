"""CI dispatch by the coordinator (AutoBot-AI#20825, plan 2026-11-28 section 8.2) + dual mode, stop-parking, Q1/Q6, own-PR approval rule."""
import importlib.machinery, importlib.util, json, os, time, unittest
from unittest import mock
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_dispatch", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_dispatch", loader))
loader.exec_module(PC)
PC.PER_PR_CI = True   # these tests drive the per-PR CI paths: switch on (owner 2026-12-09 default is off)
FETCH = PC.fetch_pr_rest
HEAD, BASE = "a" * 40, "b" * 40
SIX = list(PC.SUITE_WORKFLOWS + PC.META_WORKFLOWS)


def mkpr(n=7, head=HEAD, **extra):
    return {"number": n, "headRefName": f"issue-{n}-x", "headRefOid": head, "baseRefName": "main", "title": "t", "body": "b",
            "owner": "o", "alive": "a", "milestone": {"title": "M5"}, "labels": {"nodes": [{"name": "land-next"}]},
            "isCrossRepository": False, "author": {"login": "mrveiss"}, **extra}


class Base(unittest.TestCase):
    def setUp(self):
        PC.TICK.clear()
        self.posts, self.calls, self.runs, self.ahead, self.live, self.base = [], [], [], 0, None, BASE
        self.post_result = (0, "", "")          # or a dict wf -> (rc, out, err)
        self.cut, self.approved, self.dispatchable = False, set(), True
        saved = {k: getattr(PC, k) for k in ("sh", "sh_rc", "DRY", "cutover_done", "cutover_state", "fork_approved")}
        PC.sh, PC.sh_rc, PC.DRY = self.sh, self.sh_rc, False
        PC.cutover_done = lambda: self.cut is True
        PC.cutover_state = lambda: self.cut
        PC.fork_approved = lambda n, sha: (n, sha) in self.approved
        os.environ.pop("PR_COORDINATOR_DISPATCH", None)
        self.addCleanup(lambda: [setattr(PC, k, v) for k, v in saved.items()])
        self.addCleanup(os.environ.pop, "PR_COORDINATOR_DISPATCH", None)

    def sh_rc(self, *a):
        j = " ".join(a)
        if "/dispatches" in j:
            wf = next(x for x in a if "/dispatches" in x).split("/")[-2]
            inputs = {x.split("=")[0]: x.split("=")[1] for x in a if x.startswith("inputs[")}
            self.posts.append((wf, next(x for x in a if x.startswith("ref=")).split("=")[1], inputs))
            return self.post_result[wf] if isinstance(self.post_result, dict) and wf in self.post_result else (
                self.post_result if isinstance(self.post_result, tuple) else (0, "", ""))
        if "actions/runs?head_sha" in j:
            return 0, "\n".join(json.dumps(r) for r in self.runs), ""   # --paginate: one object per line
        if "contents/.github/workflows/ci.yml" in j:
            return 0, "on:\n  workflow_dispatch:\n" if self.dispatchable else "on:\n  pull_request:\n", ""
        self.calls.append(a)
        return 0, "", ""

    def sh(self, *a, **k):
        j = " ".join(a)
        self.calls.append(a)
        if "compare/" in j and j.endswith("...main --jq .ahead_by") or ("...main" in j and "ahead_by" in j):
            return str(self.ahead)
        if j.endswith("--jq .status"):
            return "ahead"               # base_sha is an ancestor of the head (dispatch_gate)
        if "merge_base_commit" in j:
            return self.base
        if "--jq .head.sha" in j:
            return self.live if self.live is not None else HEAD
        return ""

    def tick(self, p, seen, gen=0):
        PC.TICK.clear()                         # one call = one tick: per-tick memos start empty
        log, att = [], []
        owned = PC.dispatch_ci(p["number"], p, seen, log, att, gen)
        return owned, log, att

    def dispatched(self):
        return [w for w, _, _ in self.posts]


class Dispatch(Base):
    def test_1_admission_dispatches_six_once(self):
        seen = {}
        self.assertTrue(self.tick(mkpr(), seen)[0])
        self.assertEqual(self.dispatched(), SIX)
        self.assertEqual(self.posts[0][2], {"inputs[pr_number]": "7", "inputs[head_sha]": HEAD, "inputs[base_sha]": BASE})
        self.posts.clear()
        self.tick(mkpr(), seen)
        self.assertEqual(self.posts, [])

    def test_2_new_head_six_body_edit_four(self):
        seen = {}
        self.tick(mkpr(), seen)
        self.posts.clear()
        new = "c" * 40
        self.live = new
        self.tick(mkpr(head=new), seen)
        self.assertEqual(self.dispatched(), SIX)
        self.posts.clear()
        self.tick(mkpr(head=new, body="edited"), seen)
        self.assertEqual(self.dispatched(), list(PC.META_WORKFLOWS))

    def test_3_grace_retry_then_one_no_ci_page(self):
        seen, att_all = {}, []
        self.tick(mkpr(), seen)
        self.posts.clear()
        self.tick(mkpr(), seen)                                   # younger than the grace, no listed run
        self.assertEqual(self.posts, [])
        for _ in range(PC.DISPATCH_MAX_TRIES + 1):
            for k, v in seen.items():
                if isinstance(v, dict):
                    v["ts"] -= PC.DISPATCH_GRACE_SECS + 1
            _, _, att = self.tick(mkpr(), seen)
            att_all += att
        self.assertEqual(len(self.posts), 6 * (PC.DISPATCH_MAX_TRIES - 1))   # tries 2 and 3, then stop
        self.assertEqual([a["kind"] for a in att_all if a["kind"] == "no-ci" and a["workflow"] == "ci.yml"], ["no-ci"])

    def test_4_listed_run_without_key_is_adopted(self):
        self.runs = [{"id": 1, "path": f".github/workflows/{w}", "status": "in_progress", "conclusion": None} for w in SIX]
        self.tick(mkpr(), {})
        self.assertEqual(self.posts, [])

    def test_5_cancelled_run_is_not_started_and_not_redispatched(self):
        runs = [{"id": 1, "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "cancelled"}]
        self.assertFalse(PC.suite_started(runs, "ci.yml"))
        self.runs = runs
        self.tick(mkpr(), {})
        self.assertNotIn("ci.yml", self.dispatched())

    def test_6_dry_dispatches_nothing_writes_no_key(self):
        PC.DRY, seen = True, {}
        _, log, _ = self.tick(mkpr(), seen)
        self.assertEqual(self.posts, [])
        self.assertFalse([k for k in seen if ":dispatch:" in k])
        self.assertTrue(any(l.startswith("dispatch #7 ci.yml") for l in log))

    def test_7_422_falls_back(self):
        err = (1, "", "gh: Workflow does not have 'workflow_dispatch' trigger (HTTP 422)")
        self.post_result = {"ci.yml": err}
        seen = {}
        self.assertFalse(self.tick(mkpr(), seen)[0])             # before cutover: legacy path, nothing else dispatched
        self.assertEqual(self.dispatched(), ["ci.yml"])
        self.assertFalse(self.tick(mkpr(), seen)[0])             # marked unavailable for this head: no second call
        self.assertEqual(self.dispatched(), ["ci.yml"])

    def test_7b_422_after_cutover_syncs_behind_or_pages(self):
        self.cut = True
        self.post_result = {"ci.yml": (1, "", "Unexpected inputs provided (HTTP 422)")}
        owned, _, att = self.tick(mkpr(), {})
        self.assertTrue(owned)
        self.assertEqual([a["kind"] for a in att], ["no-ci"])
        self.ahead, self.posts, self.calls = 0, [], []
        self.ahead, self.live = 3, "d" * 40                       # no dispatch inputs on the ref: sync is the way
        self.tick(mkpr(n=8, head="d" * 40), {})
        self.assertTrue(any("update-branch" in " ".join(c) for c in self.calls))
        self.assertEqual(self.dispatched(), ["ci.yml"])           # the refused attempt only; the sync is not "for CI"

    def test_8_fork_without_approval_pages_once_no_dispatch(self):
        self.cut, seen = True, {}
        fork = mkpr(isCrossRepository=True)
        PC.fork_approved = lambda n, sha: False
        a1 = self.tick(fork, seen)[2]
        a2 = self.tick(fork, seen)[2]
        self.assertEqual(self.posts, [])
        self.assertEqual(len(a1) + len(a2), 1)
        self.assertEqual(a1[0]["kind"], "fork-approval")
        self.assertIn("awaits owner approval to run with repo secrets", a1[0]["detail"])

    def test_9_fork_with_approval_mirrors_and_dispatches_on_mirror(self):
        self.cut, self.approved = True, {(7, HEAD)}
        fork = mkpr(isCrossRepository=True)
        self.tick(fork, {})
        self.assertTrue(any(c[:4] == ("gh", "api", "-X", "POST") and f"repos/{PC.REPO}/git/refs" in c and f"sha={HEAD}" in c
                            and "ref=refs/heads/ci/pr-7" in c for c in self.calls))
        self.assertEqual({r for _, r, _ in self.posts}, {"ci/pr-7"})
        self.assertIn((PC.REPO, "ci/pr-7"), PC.mirror_keep_heads([fork], [7]))
        self.assertNotIn((PC.REPO, "ci/pr-7"), PC.mirror_keep_heads([fork], []))

    def test_9b_a_new_fork_head_needs_a_new_approval(self):
        self.cut, self.approved = True, {(7, HEAD)}
        self.tick(mkpr(isCrossRepository=True, head="e" * 40), {})
        self.assertEqual(self.posts, [])

    def test_10_skip_dispatch_for_unpark_failed(self):
        PC.slot_ci_phase(7, mkpr(total=1), False, {}, [], [], skip_dispatch=True)
        self.assertEqual(self.posts, [])

    def test_11_recheck_bumps_generation_same_sha_no_sync_workflow(self):
        PC.RECHECK[str(7)] = HEAD[:9]
        self.addCleanup(PC.RECHECK.pop, "7", None)
        real_sh = self.sh
        PC.sh = lambda *a, **k: "1\tcompleted\tfailure" if "@tsv" in " ".join(a) else real_sh(*a, **k)
        seen = {}
        self.assertTrue(PC.slot_ci_phase(7, mkpr(total=1), False, seen, [], []))
        self.assertEqual(seen[f"7:dispatch-gen:{HEAD}"], 1)
        self.assertEqual(self.dispatched(), SIX)
        self.assertFalse([c for c in self.calls if "sync-branches-with-main.yml" in " ".join(c)])

    def test_12_head_moved_writes_no_key(self):
        self.live, seen = "f" * 40, {}
        self.tick(mkpr(), seen)
        self.assertEqual(self.posts, [])
        self.assertFalse([k for k in seen if ":dispatch:" in k])

    def test_13_kill_switch_is_legacy_only(self):
        os.environ["PR_COORDINATOR_DISPATCH"] = "0"
        self.assertFalse(self.tick(mkpr(), {})[0])
        self.assertEqual(self.posts, [])

    def test_14_merge_base_unreadable_no_dispatch_retry_next_tick(self):
        self.base, seen = "", {}
        owned, log, _ = self.tick(mkpr(), seen)
        self.assertTrue(owned)
        self.assertEqual(self.posts, [])
        self.assertTrue(any("merge base unreadable" in l for l in log))
        self.base = BASE
        self.tick(mkpr(), seen)
        self.assertEqual(self.dispatched(), SIX)

    def test_behind_head_is_dispatched_as_is_when_ref_is_dispatchable_else_legacy(self):
        self.ahead = 2
        self.dispatchable = False
        self.assertFalse(self.tick(mkpr(), {})[0])               # before cutover, no dispatch inputs on the ref: legacy
        self.assertEqual(self.posts, [])
        self.dispatchable = True
        self.live = "9" * 40
        self.assertTrue(self.tick(mkpr(n=9, head="9" * 40), {})[0])
        self.assertFalse(any("update-branch" in " ".join(c) for c in self.calls))   # owner 2026-12-09: no sync for CI
        self.assertTrue(self.posts)


class GraceMatch(unittest.TestCase):
    """#100: the grace window matches only the same PR, workflow, head and digest, at any generation."""
    NOW = 1_000_000

    def young(self, key):
        return {key: {"ts": self.NOW - 10}}

    def test_same_key_any_generation_is_within_grace(self):
        for gen in ("0", "1"):
            seen = self.young(f"7:dispatch:ci.yml:abc::{gen}")
            self.assertTrue(PC.dispatched_within_grace(7, "ci.yml", "abc", "", seen, self.NOW))

    def test_other_head_or_digest_or_prefix_digest_is_not(self):
        for key in ("7:dispatch:ci.yml:def::0", "7:dispatch:ci.yml:abc:d1:0", "7:dispatch:ci.yml:abc:d12:0"):
            self.assertFalse(PC.dispatched_within_grace(7, "ci.yml", "abc", "d1" if "d12" in key else "",
                                                        self.young(key), self.NOW), key)

    def test_old_record_is_not(self):
        seen = {"7:dispatch:ci.yml:abc::0": {"ts": self.NOW - PC.DISPATCH_GRACE_SECS - 1}}
        self.assertFalse(PC.dispatched_within_grace(7, "ci.yml", "abc", "", seen, self.NOW))


class DispatchBumpThenTick(Base):
    """#100: after `--dispatch` re-dispatches a cancelled head, the tick must not rerun it while the run is unlisted."""
    CANCELLED = [{"id": 1, "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "cancelled"}]

    def setUp(self):
        super().setUp()
        self.runs, self.reruns = list(self.CANCELLED), []
        real_sh = self.sh

        def fake(*a, **k):
            if "@tsv" in " ".join(a):                      # the tick's own runs listing: still only the cancelled run
                return "1\tcompleted\tcancelled"
            if a[:2] == ("gh", "run"):
                self.reruns.append(a)
                return ""
            return real_sh(*a, **k)
        PC.sh = fake

    def bumped_seen(self):
        seen = {}
        self.assertTrue(PC.dispatch_ci(7, mkpr(total=1), seen, [], [], 1))   # --dispatch gen-1 bump
        self.assertEqual(self.dispatched(), SIX)
        return seen

    def test_no_rerun_and_no_second_dispatch_inside_the_grace_window(self):
        seen = self.bumped_seen()
        self.posts.clear()
        PC.slot_ci_phase(7, mkpr(total=1), False, seen, [], [])
        self.assertEqual(self.reruns, [])
        self.assertEqual(self.posts, [])

    def test_after_the_grace_window_the_rerun_resumes(self):
        seen = self.bumped_seen()
        for v in seen.values():
            if isinstance(v, dict):
                v["ts"] -= PC.DISPATCH_GRACE_SECS + 1
        self.posts.clear()
        self.assertTrue(PC.slot_ci_phase(7, mkpr(total=1), False, seen, [], []))
        self.assertEqual(len(self.reruns), 1)


class Cutover(unittest.TestCase):
    def test_detection(self):
        pr_trig = "name: CI\non:\n  pull_request:\n    types: [opened]\n  workflow_dispatch:\n"
        self.assertFalse(PC.workflow_cut_over(pr_trig))
        self.assertFalse(PC.workflow_cut_over("on: [push, pull_request]\n"))
        self.assertFalse(PC.workflow_cut_over("on: pull_request_target\n"))
        self.assertTrue(PC.workflow_cut_over("on:\n  push:\n    branches: [main]\n  # pull_request: gone\n  merge_group:\n  workflow_dispatch:\n    inputs:\n      pr_number:\n        description: Pull request this run is for\n"))
        self.assertFalse(PC.workflow_cut_over("on:\n  push:\n"))          # no workflow_dispatch: not cut over
        self.assertFalse(PC.workflow_cut_over(""))                         # unreadable: not cut over

    def test_unreadable_main_is_not_cutover(self):
        saved = PC.sh_rc
        PC.sh_rc = lambda *a: (1, "", "boom")
        PC._CUT.clear()
        self.addCleanup(lambda: (setattr(PC, "sh_rc", saved), PC._CUT.clear()))
        self.assertFalse(PC.cutover_done())


class Round2(Base):
    """PR #78 review round."""
    def started_run(self, wf="ci.yml", created=None, **kw):
        return {"id": 5, "path": f".github/workflows/{wf}", "status": "in_progress", "conclusion": None,
                "created_at": created or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 5)), **kw}

    def test_recheck_generation_with_started_dispatched_run_never_redispatches(self):
        seen = {}
        self.tick(mkpr(), seen, 1)
        self.posts.clear()
        self.runs = [self.started_run(w) for w in SIX]
        for v in seen.values():
            if isinstance(v, dict):
                v["ts"] -= PC.DISPATCH_GRACE_SECS * 5
        for _ in range(3):
            _, _, att = self.tick(mkpr(), seen, 1)
            self.assertEqual(att, [])
        self.assertEqual(self.posts, [])

    def test_recheck_generation_run_id_match(self):
        key = PC.dispatch_key(7, "ci.yml", HEAD, "", 1)
        seen = {key: {"ts": 1, "run_id": 5, "tries": 1}}
        self.assertEqual(PC._decide(7, "ci.yml", HEAD, "", 1, [self.started_run()], seen, 10 ** 9), "skip")
        self.assertEqual(PC._decide(7, "ci.yml", HEAD, "", 1, [], seen, 10 ** 9), "go")

    def test_mirror_key_with_deleted_ref_recreates(self):
        self.cut, self.approved = True, {(7, HEAD)}
        fork, seen = mkpr(isCrossRepository=True), {f"7:fork-mirror:{HEAD}": 1}
        real = self.sh_rc
        PC.sh_rc = lambda *a: (1, "", "Not Found") if "git/ref/heads" in " ".join(a) else real(*a)
        self.assertEqual(PC.mirror_fork_head(7, fork, seen, [], []), "ci/pr-7")
        self.assertTrue(any("ref=refs/heads/ci/pr-7" in c for c in self.calls))

    def test_mirror_key_with_live_ref_is_trusted(self):
        self.cut, self.approved = True, {(7, HEAD)}
        real = self.sh_rc
        PC.sh_rc = lambda *a: (0, HEAD, "") if "git/ref/heads" in " ".join(a) else real(*a)
        PC.mirror_fork_head(7, mkpr(isCrossRepository=True), {f"7:fork-mirror:{HEAD}": 1}, [], [])
        self.assertFalse([c for c in self.calls if "git/refs" in " ".join(c)])

    def test_mirror_cleanup_drops_the_key(self):
        seen = {f"7:fork-mirror:{HEAD}": 1, f"8:fork-mirror:{HEAD}": 1}
        PC.sh = lambda *a, **k: f"refs/heads/ci/pr-7 {HEAD}" if "matching-refs" in " ".join(a) else ""
        PC.mirror_cleanup([], [], [], seen)
        self.assertEqual(list(seen), [f"8:fork-mirror:{HEAD}"])

    def test_unreadable_cutover_is_none_and_do_nothing(self):
        self.cut = None
        owned, log, _ = self.tick(mkpr(), {})
        self.assertTrue(owned)
        self.assertEqual(self.posts, [])
        self.assertTrue(any("unreadable" in l for l in log))
        PC.unpark_phase([{"number": 2, "isDraft": True, "headRefOid": HEAD, "labels": {"nodes": [{"name": "ci-parked"}]}}], [], [])
        self.assertEqual(self.calls, [])

    def test_dual_mode_dispatches_only_a_cut_over_head(self):
        self.cut = False
        self.dispatchable = False                      # head ci.yml still has pull_request
        self.assertFalse(self.tick(mkpr(), {})[0])
        self.assertEqual(self.posts, [])
        orig = self.sh_rc
        PC.sh_rc = lambda *a: (0, "on:\n  pull_request:\n  workflow_dispatch:\n", "") if "contents/.github" in " ".join(a) else orig(*a)
        self.assertFalse(self.tick(mkpr(n=9, head="9" * 40), {})[0])
        self.assertEqual(self.posts, [])
        PC.sh_rc = lambda *a: (0, "on:\n  workflow_dispatch:\n", "") if "contents/.github" in " ".join(a) else orig(*a)
        self.live = "8" * 40
        self.assertTrue(self.tick(mkpr(n=10, head="8" * 40), {})[0])
        self.assertEqual(self.dispatched(), SIX)

    def test_prune_seen_old_keys(self):
        now, old = int(time.time()), int(time.time()) - 15 * 86400
        seen = {"7:dispatch:ci.yml:x::0": {"ts": old}, "8:dispatch:ci.yml:x::0": {"ts": now},
                "7:ref-dispatchable:x": {"ok": True, "ts": old}, "8:ref-dispatchable:x": {"ok": True, "ts": now},
                "queue-runaway:2020-01-01": old, "queue-runaway:2026-11-28": now, "7:other": old}
        PC.prune_seen(seen, now)
        self.assertEqual(sorted(seen), ["7:other", "8:dispatch:ci.yml:x::0", "8:ref-dispatchable:x", "queue-runaway:2026-11-28"])

    def test_dispatch_cli_lock_held_retries_then_exits_nonzero(self):
        saved = {k: getattr(PC, k) for k in ("take_pass_lock", "LOCK_RETRIES")}
        PC.take_pass_lock, PC.LOCK_RETRIES = lambda: None, 3
        self.addCleanup(lambda: [setattr(PC, k, v) for k, v in saved.items()])
        t = PC.time.sleep
        sleeps = []
        PC.time.sleep = sleeps.append
        self.addCleanup(lambda: setattr(PC.time, "sleep", t))
        self.assertEqual(PC.dispatch_cli(7), 1)
        self.assertEqual(len(sleeps), 3)


class AdmissionOrder(unittest.TestCase):
    def test_arrival_order_ignores_milestone_and_created_at(self):
        mk = lambda n, ms, c: {"number": n, "milestone": {"title": ms}, "createdAt": c}
        prs = [mk(30, "M1", "2026-01-01"), mk(10, "M8", "2026-12-01"), mk(20, "", "2026-06-01")]
        self.assertEqual([p["number"] for p in sorted(prs, key=PC.admission_key)], [10, 20, 30])


class StopParking(Base):
    def parked(self, n, draft=True):
        return {"number": n, "isDraft": draft, "headRefOid": HEAD, "labels": {"nodes": [{"name": "ci-parked"}]}}

    def test_after_cutover_no_new_parks(self):
        self.cut = True
        PC.unpark_phase([{"number": 1, "isDraft": False, "headRefOid": HEAD, "labels": {"nodes": []}}], [], [])
        self.assertEqual(self.calls, [])

    def test_before_cutover_non_slot_parked_pr_stays_parked(self):
        PC.unpark_phase([self.parked(2)], [], [])
        self.assertEqual(self.calls, [])

    def test_before_cutover_admitted_parked_pr_is_unparked(self):
        PC.unpark_phase([self.parked(2)], [2], [])
        self.assertIn(("gh", "pr", "ready", "2", "--repo", PC.REPO), self.calls)

    def test_after_cutover_every_parked_pr_is_unparked_once(self):
        self.cut = True
        PC.unpark_phase([self.parked(2), self.parked(3)], [], [])
        self.assertIn(("gh", "pr", "ready", "2", "--repo", PC.REPO), self.calls)
        self.assertIn(("gh", "pr", "ready", "3", "--repo", PC.REPO), self.calls)
        self.assertEqual(len([c for c in self.calls if "--remove-label" in c]), 2)


class FindingsGate(Base):
    def setUp(self):
        super().setUp()
        self.cut = True
        PC.fetch_pr_rest = lambda n: mkpr(n)
        self.addCleanup(lambda: setattr(PC, "fetch_pr_rest", FETCH))
        self.t = time.sleep
        PC.time.sleep = lambda s: None
        self.addCleanup(lambda: setattr(PC.time, "sleep", self.t))

    def run_gate(self, conclusion, status="completed"):
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 5))
        self.runs = [{"id": 1, "path": ".github/workflows/pr-blocking-findings.yml", "status": status,
                      "conclusion": conclusion, "created_at": now}]
        return PC.findings_gate_cli(7)

    def test_success_is_zero_and_dispatches_only_the_findings_workflow(self):
        self.assertEqual(self.run_gate("success"), 0)
        self.assertEqual(self.dispatched(), ["pr-blocking-findings.yml"])

    def test_failure_is_one(self):
        self.assertEqual(self.run_gate("failure"), 1)

    def test_timeout_is_one(self):
        PC.FINDINGS_WAIT_SECS = 0
        self.addCleanup(setattr, PC, "FINDINGS_WAIT_SECS", 300)
        self.assertEqual(self.run_gate(None, "in_progress"), 1)

    def _inflight(self, status, title="PR #7 @ " + HEAD):
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 120))
        return {"id": 9, "path": ".github/workflows/pr-blocking-findings.yml", "status": status,
                "conclusion": None, "created_at": now, "display_title": title}

    def test_an_inflight_run_is_adopted_not_redispatched(self):
        """#240: a re-dispatch cancels the queued run (concurrency), so every retry lost its place in the queue."""
        self.runs = [self._inflight("queued")]
        clock = [time.time()]
        with mock.patch.object(PC.time, "time", lambda: clock[0]), \
                mock.patch.object(PC.time, "sleep", lambda secs: clock.__setitem__(0, clock[0] + secs)):
            self.assertEqual(PC.findings_gate_cli(7), 4)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.dispatched(), [])

    def _adopted_in_progress(self, job_started_ago, job_status="in_progress"):
        """A run created 600s ago (queued past FINDINGS_WAIT_SECS), now in_progress; first job started `ago` s back."""
        run = self._inflight("in_progress")
        run["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 600))
        run["run_started_at"] = run["created_at"]                  # GitHub: equal to created_at, not the real start
        self.runs = [run]
        started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - job_started_ago))
        real = PC.sh_rc
        job = json.dumps({"status": job_status, "started_at": started})
        PC.sh_rc = lambda *a, **k: (0, job, "") if "/jobs" in " ".join(a) else real(*a, **k)
        self.addCleanup(setattr, PC, "sh_rc", real)
        clock = [time.time()]
        with mock.patch.object(PC.time, "time", lambda: clock[0]), \
                mock.patch.object(PC.time, "sleep", lambda secs: clock.__setitem__(0, clock[0] + secs)):
            return PC.findings_gate_cli(7)

    def test_a_run_queued_600s_that_just_started_is_not_timed_out(self):
        """#176/#240: the in-progress clock is the job's started_at, never created_at / run_started_at."""
        self.assertEqual(self._adopted_in_progress(0), 4)           # still running at the call budget: pending, not 1

    def test_a_waiting_job_is_not_a_started_job(self):
        """A job in `waiting` has a started_at but has not run: no start time, so the now-based fallback applies."""
        self.runs = []
        real = PC.sh_rc
        job = json.dumps({"status": "waiting", "started_at": "2026-01-01T00:00:00Z"})
        PC.sh_rc = lambda *a, **k: (0, job, "") if "/jobs" in " ".join(a) else real(*a, **k)
        self.addCleanup(setattr, PC, "sh_rc", real)
        self.assertIsNone(PC._job_started(5))
        self.assertEqual(self._adopted_in_progress(400, "waiting"), 4)   # fallback = now: not timed out

    def _jobs_out(self, *jobs):
        real = PC.sh_rc
        out = "\n".join(json.dumps(j) for j in jobs)
        PC.sh_rc = lambda *a, **k: (0, out, "") if "/jobs" in " ".join(a) else real(*a, **k)
        self.addCleanup(setattr, PC, "sh_rc", real)

    def test_a_null_started_at_does_not_discard_the_valid_jobs(self):
        self._jobs_out({"status": "in_progress", "conclusion": None, "started_at": None},
                       {"status": "in_progress", "conclusion": None, "started_at": "2026-01-01T00:00:10Z"})
        self.assertEqual(PC._job_started(5), PC._epoch("2026-01-01T00:00:10Z"))

    def test_a_skipped_completed_job_is_not_a_started_job(self):
        self._jobs_out({"status": "completed", "conclusion": "skipped", "started_at": "2026-01-01T00:00:00Z"},
                       {"status": "completed", "conclusion": "success", "started_at": "2026-01-01T00:00:30Z"})
        self.assertEqual(PC._job_started(5), PC._epoch("2026-01-01T00:00:30Z"))

    def test_a_job_started_400s_ago_times_out(self):
        self.assertEqual(self._adopted_in_progress(400), 1)

    def test_another_prs_inflight_run_is_not_adopted(self):
        self.runs = [self._inflight("queued", "PR #8 @ " + HEAD)]
        self.assertIsNone(PC._inflight_findings_run(7, HEAD))

    def test_a_completed_run_is_never_adopted(self):
        self.runs = [self._inflight("completed")]
        self.assertIsNone(PC._inflight_findings_run(7, HEAD))

    def sh_rc(self, *a):
        """A dispatch also makes a fresh, completed run appear, as GitHub does: the wait must adopt THAT one."""
        out = super().sh_rc(*a)
        if "/dispatches" in " ".join(a) and getattr(self, "fresh_run_on_dispatch", False):
            self.runs.append({"id": 99, "path": ".github/workflows/pr-blocking-findings.yml", "status": "completed",
                              "conclusion": "success", "created_at": PC._iso(time.time() + 5),
                              "display_title": "PR #7 @ " + HEAD})
        return out

    def _at(self, delta):
        """ISO stamp `delta` seconds after the stale run ended; the whole timeline is in the past, so the stale run
        stays older than the gate's t0 and only a run created after the dispatch can be adopted."""
        return PC._iso(self.ended + delta)

    def _ended_success(self):
        self.ended = time.time() - 600
        self.runs = [{"id": 31, "path": ".github/workflows/pr-blocking-findings.yml", "status": "completed",
                      "conclusion": "success", "created_at": PC._iso(self.ended - 300),
                      "updated_at": PC._iso(self.ended), "display_title": "PR #7 @ " + HEAD}]

    @staticmethod
    def _line(stamp, user="alice"):
        return json.dumps({"u": user, "t": stamp})

    def _activity(self, **by_path):
        """Review-activity feeds by path fragment -> (rc, out); anything else answers as the Base fake does."""
        real = PC.sh_rc
        feeds = {"pulls/7/reviews": (0, ""), "pulls/7/comments": (0, ""), "issues/7/comments": (0, ""), **by_path}

        def fake(*a, **k):
            j = " ".join(a)
            hit = next((v for f, v in feeds.items() if f in j), None)
            return (hit[0], hit[1], "boom" if hit[0] else "") if hit else real(*a, **k)
        PC.sh_rc = fake
        self.addCleanup(setattr, PC, "sh_rc", real)

    def test_a_success_at_the_head_with_no_review_activity_after_it_is_reused(self):
        """#176 AC2: nothing was said since the run ended, so its verdict still holds: nothing is dispatched."""
        self._ended_success()
        self._activity(**{"pulls/7/reviews": (0, self._line(self._at(-3600)))})
        self.assertEqual(PC.findings_gate_cli(7), 0)
        self.assertEqual(self.posts, [])

    def test_review_activity_after_the_run_dispatches_a_fresh_one(self):
        for feed in ("pulls/7/reviews", "pulls/7/comments", "issues/7/comments"):
            self.posts.clear()
            self._ended_success()
            self.fresh_run_on_dispatch = True
            self._activity(**{feed: (0, self._line(self._at(1)))})
            PC.TICK.clear()
            self.assertEqual(PC.findings_gate_cli(7), 0, feed)     # the fresh dispatch succeeds (Base fake)
            self.assertEqual(self.dispatched(), ["pr-blocking-findings.yml"], feed)
            adopted = PC._newest_findings_run(HEAD, time.time(), None)
            self.assertEqual(adopted["id"], 99, feed)              # the fresh run, never the stale pre-dispatch 31

    def test_the_runs_own_comment_does_not_void_the_reuse(self):
        """Actions' comment lands after the run ends; it is not review activity (#176 AC2)."""
        self._ended_success()
        self._activity(**{"issues/7/comments": (0, self._line(self._at(5), "github-actions[bot]"))})
        self.assertEqual(PC.findings_gate_cli(7), 0)
        self.assertEqual(self.posts, [])

    def test_an_edit_of_an_old_comment_is_not_new_activity_but_a_new_one_is(self):
        """The walkthrough is rewritten on every push: the feed reads created_at, so only the creation stamp counts."""
        self._ended_success()
        self._activity(**{"issues/7/comments": (0, self._line(self._at(-3600), "coderabbitai[bot]"))})
        self.assertIsNotNone(PC._reusable_findings_success(7, HEAD))
        self._activity(**{"pulls/7/comments": (0, self._line(self._at(180), "coderabbitai[bot]"))})
        self.assertIsNone(PC._reusable_findings_success(7, HEAD))

    def test_the_feeds_ask_for_creation_and_submission_stamps_not_edit_stamps(self):
        fields = dict(PC.REVIEW_ACTIVITY_PATHS)
        self.assertEqual(fields, {"pulls/{n}/reviews": "submitted_at", "pulls/{n}/comments": "created_at",
                                  "issues/{n}/comments": "created_at"})

    def test_an_unreadable_activity_feed_is_not_quiet(self):
        self._ended_success()
        self._activity(**{"issues/7/comments": (1, "")})
        self.assertIsNone(PC._reusable_findings_success(7, HEAD))

    def test_a_failed_or_foreign_run_is_never_reused(self):
        self._activity()
        self._ended_success()
        self.runs[0]["conclusion"] = "failure"
        self.assertIsNone(PC._reusable_findings_success(7, HEAD))
        self._ended_success()
        self.runs[0]["display_title"] = "PR #8 @ " + HEAD
        self.assertIsNone(PC._reusable_findings_success(7, HEAD))

    def test_three_cutover_states(self):
        self.cut = None
        self.assertEqual(self.run_gate("success"), 1)          # unreadable: no merge
        self.assertEqual(self.posts, [])
        self.cut = False
        self.assertEqual(self.run_gate("success"), 3)          # readable, not cut over
        self.cut = True
        self.assertEqual(self.run_gate("success"), 0)          # cut over

    def test_newer_failure_is_not_masked_by_an_older_success(self):
        mk = lambda i, c, dt: {"id": i, "path": ".github/workflows/pr-blocking-findings.yml", "status": "completed",
                               "conclusion": c, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + dt))}
        self.runs = [mk(2, "failure", 20), mk(1, "success", 5)]     # API order: newest first
        self.assertEqual(PC.findings_gate_cli(7), 1)
        self.runs = [mk(2, "failure", 20), mk(1, "success", 5)]
        self.assertEqual(PC._wait_findings(7, HEAD, time.time(), 1), 0)   # a known run id wins

    def test_wait_sees_a_run_that_completes_after_the_first_poll(self):
        """The tick memo held the pre-completion list, so a run finishing mid-wait was never seen (2026-12-09)."""
        mk = lambda st, c: {"id": 5, "path": ".github/workflows/pr-blocking-findings.yml", "status": st,
                            "conclusion": c, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        states = iter([[mk("in_progress", None)], [mk("completed", "success")]])
        PC.TICK.clear()
        self.addCleanup(PC.TICK.clear)
        orig = PC._dispatched_runs
        self.addCleanup(setattr, PC, "_dispatched_runs", orig)
        PC._dispatched_runs = lambda sha: next(states)
        PC.dispatched_runs(HEAD)                                   # warm the memo with the in-progress list
        self.addCleanup(setattr, PC.time, "sleep", PC.time.sleep)
        PC.time.sleep = lambda s: None
        self.assertEqual(PC._wait_findings(7, HEAD, time.time() - 1, 5), 0)

    def _clocked_wait(self, states):
        """Run _wait_findings over a scripted run-state list with a fake clock that advances 10s per poll."""
        mk = lambda st, c: {"id": 5, "path": ".github/workflows/pr-blocking-findings.yml", "status": st,
                            "conclusion": c, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(0))}
        seq = iter(states)
        clock = [1000.0]
        orig_runs, orig_time, orig_sleep = PC._dispatched_runs, PC.time.time, PC.time.sleep
        self.addCleanup(setattr, PC, "_dispatched_runs", orig_runs)
        self.addCleanup(setattr, PC.time, "time", orig_time)
        self.addCleanup(setattr, PC.time, "sleep", orig_sleep)
        PC._dispatched_runs = lambda sha: [mk(*next(seq))]
        PC.time.time = lambda: clock[0]
        PC.time.sleep = lambda secs: clock.__setitem__(0, clock[0] + secs)
        return PC._wait_findings(7, HEAD, 0, 5)

    def test_a_run_queued_past_the_run_bound_still_lands_when_it_succeeds(self):
        """#176: a deep Actions queue refused a green stack at FINDINGS_WAIT_SECS while the run was still queued."""
        self.addCleanup(setattr, PC, "FINDINGS_WAIT_SECS", PC.FINDINGS_WAIT_SECS)
        PC.FINDINGS_WAIT_SECS = 30
        states = [("queued", None)] * 60 + [("in_progress", None), ("completed", "success")]
        self.assertEqual(self._clocked_wait(states), 0)

    def test_a_run_that_never_starts_times_out_at_the_queue_bound(self):
        self.addCleanup(setattr, PC, "FINDINGS_QUEUE_SECS", PC.FINDINGS_QUEUE_SECS)
        PC.FINDINGS_QUEUE_SECS = 100
        self.assertEqual(self._clocked_wait([("queued", None)] * 50), 1)

    def test_a_started_run_that_stalls_times_out_at_the_run_bound(self):
        self.addCleanup(setattr, PC, "FINDINGS_WAIT_SECS", PC.FINDINGS_WAIT_SECS)
        PC.FINDINGS_WAIT_SECS = 30
        self.assertEqual(self._clocked_wait([("in_progress", None)] * 50), 1)

    def test_before_cutover_and_kill_switch_are_not_applicable(self):
        self.cut = False
        self.assertEqual(self.run_gate("failure"), 3)
        self.cut = True
        os.environ["PR_COORDINATOR_DISPATCH"] = "0"
        self.assertEqual(self.run_gate("failure"), 3)
        self.assertEqual(self.posts, [])


class Misc(unittest.TestCase):
    def test_runaway_attention_at_threshold_once_a_day(self):
        seen, att = {}, []
        PC.runaway_page([1] * (PC.RUNAWAY_THRESHOLD - 1), seen, att)
        self.assertEqual(att, [])
        PC.runaway_page([1] * PC.RUNAWAY_THRESHOLD, seen, att)
        PC.runaway_page([1] * PC.RUNAWAY_THRESHOLD, seen, att)
        self.assertEqual([a["kind"] for a in att], ["pr-queue-runaway"])
        self.assertEqual(PC.RUNAWAY_THRESHOLD, 25)


class OwnPrApproval(Base):
    """Owner 2026-11-28: a ledger approve applies to EXTERNAL PRs only."""
    class R:
        def hgetall(self, k): return {}          # no ledger review at all

    def land(self, p):
        log, att, seen = [], [], {}
        saved = PC.proof_status
        PC.proof_status = lambda *a: ""
        PC.review_carries = lambda *a: False
        self.addCleanup(lambda: setattr(PC, "proof_status", saved))
        p.update(reviewThreads={"nodes": []})
        PC.slot_land_phase(p["number"], p, self.R(), seen, log, att)
        return log, att

    def test_own_pr_without_ledger_review_merges_when_green(self):
        log, att = self.land(mkpr())
        self.assertIn("merge #7", log)
        self.assertEqual(att, [])

    def test_green_slot_pr_merges_while_other_slot_is_mid_suite(self):
        # owner 2026-11-28: no FIFO wait; slot_land_phase takes no landing_head, the unblocker lane is admission only
        log, att = self.land(mkpr(22342))
        self.assertIn("merge #22342", log)
        self.assertFalse([l for l in log if "waits for an older" in l])

    def test_both_green_lower_number_merges_first(self):
        self.assertEqual(PC.land_order([22380, 22342]), [22342, 22380])

    def test_external_pr_without_approval_does_not_merge(self):
        for extra in ({"isCrossRepository": True}, {"author": {"login": "someone"}}):
            log, att = self.land(mkpr(**extra))
            self.assertNotIn("merge #7", log)
            self.assertEqual([a["kind"] for a in att], ["review"])

    def test_own_pr_with_invalid_proof_does_not_merge(self):
        p = mkpr(reviewThreads={"nodes": []})
        PC.proof_status = lambda *a: "table missing"
        self.addCleanup(lambda: setattr(PC, "proof_status", PC.proof_status))
        log = []
        PC.slot_land_phase(7, p, self.R(), {}, log, [])
        self.assertNotIn("merge #7", log)


if __name__ == "__main__":
    unittest.main()
