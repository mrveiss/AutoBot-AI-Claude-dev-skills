"""ledger (#96): carried approve (`record_carry`, `current`, `cmd_review` clearing it), the `stale` CI label, the red
rollup refresh and the `holds` row format safe-merge parses. No redis, no gh."""
import contextlib, importlib.machinery, importlib.util, io, subprocess, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "ledger")
loader = importlib.machinery.SourceFileLoader("ledger_under_test", PATH)
LG = importlib.util.module_from_spec(importlib.util.spec_from_loader("ledger_under_test", loader))
loader.exec_module(LG)
A, B, M = "a" * 40, "b" * 40, "c" * 40


class FakeR:
    def __init__(self, **h): self.h, self.events = {"lg:pr:7": dict(h)}, []
    def hgetall(self, k): return dict(self.h.get(k, {}))
    def hget(self, k, f): return self.h.get(k, {}).get(f)
    def hset(self, k, mapping): self.h.setdefault(k, {}).update(mapping)
    def hdel(self, k, *fields): [self.h.get(k, {}).pop(f, None) for f in fields]
    def persist(self, k): pass
    def scan_iter(self, pat):
        return [k for k in self.h if k.startswith(pat.rstrip("*"))]
    def ttl(self, k): return 3600
    def zrange(self, k, a, b): return []
    def xadd(self, stream, body, **kw): self.events.append(body)


class Base(unittest.TestCase):
    def setUp(self):
        self._as = LG.AS
        LG.AS = "pr-coordinator"
        self.addCleanup(setattr, LG, "AS", self._as)
        self.verified = M                      # what the merge re-verification answers; "" = not a clean merge
        self._cmc = LG.clean_merge_carry
        LG.clean_merge_carry = lambda approved, head, pr, exclude=(): self.verified
        self.addCleanup(setattr, LG, "clean_merge_carry", self._cmc)


class Carry(Base):
    def test_carry_recorded_names_both_parents_and_makes_head_current(self):
        r = FakeR(review_verdict="approve", review_sha=A, head=B)
        self.assertEqual(LG.record_carry(r, "7", A, B, M), "")
        d = r.hgetall("lg:pr:7")
        self.assertEqual((d["carried_sha"], d["carried_from"], d["carried_main_parent"]), (B, A, M))
        self.assertTrue(LG.current(d))
        self.assertEqual(r.events[-1]["type"], "review.carried")
        self.assertEqual((r.events[-1]["approved"], r.events[-1]["main_parent"]), (A[:9], M[:9]))

    def test_coordinator_session_name_is_the_same_role(self):
        self.assertTrue(LG.is_coordinator("autobot-ai-coord") and LG.is_coordinator("pr-coordinator"))
        self.assertFalse(LG.is_coordinator("autobot-ai-d0"))

    def test_unapproved_or_wrong_base_is_refused(self):
        self.assertIn("no approve", LG.record_carry(FakeR(review_verdict="blocked", review_sha=A), "7", A, B, M))
        self.assertIn("no approve", LG.record_carry(FakeR(review_verdict="approve", review_sha=A), "7", "d" * 40, B, M))

    def test_carry_chains_from_a_carried_head(self):
        r = FakeR(review_verdict="approve", review_sha=A, head=B)
        LG.record_carry(r, "7", A, B, M)
        self.assertEqual(LG.record_carry(r, "7", B, "e" * 40, M), "")

    def test_without_carry_a_moved_head_is_stale(self):
        self.assertFalse(LG.current({"head": B, "review_sha": A, "review_verdict": "approve"}))

    def test_new_review_clears_the_carry(self):
        r = FakeR(review_verdict="approve", review_sha=A, head=B)
        LG.record_carry(r, "7", A, B, M)
        self.addCleanup(setattr, LG, "gh", LG.gh)
        LG.gh = lambda *a, **k: type("P", (), {"returncode": 0, "stdout": B})()
        LG.cmd_review(r, type("A", (), {"pr": "7", "sha": B, "verdict": "blocked", "note": ""})())
        self.assertNotIn("carried_sha", r.hgetall("lg:pr:7"))


    def test_head_that_is_not_a_clean_merge_is_refused_whatever_the_arguments_say(self):
        r = FakeR(review_verdict="approve", review_sha=A, head=B)
        self.verified = ""
        self.assertIn("not a clean merge", LG.record_carry(r, "7", A, B, M))
        self.verified = "d" * 40                              # clean, but onto a different main parent than claimed
        self.assertIn("not a clean merge", LG.record_carry(r, "7", A, B, M))
        self.assertNotIn("carried_sha", r.hgetall("lg:pr:7"))

    def carry_cmd(self, identity, r, exclude=None):
        LG.AS = identity
        a = type("A", (), {"pr": "7", "approved": A, "head": B, "main_parent": M, "exclude": exclude})()
        with contextlib.redirect_stdout(io.StringIO()):
            return LG.cmd_carry(r, a)

    def test_only_the_coordinator_identity_may_carry(self):
        r = FakeR(review_verdict="approve", review_sha=A, head=B)
        for who in ("autobot-ai-d0", "poller", "session-abc"):
            with self.assertRaises(SystemExit) as e:
                self.carry_cmd(who, r)
            self.assertIn("only the pr-coordinator identity", str(e.exception))
        self.assertNotIn("carried_sha", r.hgetall("lg:pr:7"))
        self.assertEqual(self.carry_cmd("pr-coordinator", r), 0)
        self.assertEqual(r.hgetall("lg:pr:7")["carried_sha"], B)

    def test_exclude_takes_only_literal_generated_files(self):
        gen = "autobot-frontend/src/types/generated/api.ts"
        r = FakeR(review_verdict="approve", review_sha=A, head=B)
        for bad in ("scripts/ledger", ":(top)scripts/ledger", "*.py", "autobot-frontend/src/types/generated/*",
                    f":(glob){gen}", "../x"):
            with self.assertRaises(SystemExit) as e:
                self.carry_cmd("pr-coordinator", r, [gen, bad])
            self.assertIn("--exclude takes only generated files", str(e.exception))
        self.assertNotIn("carried_sha", r.hgetall("lg:pr:7"))
        self.assertEqual(self.carry_cmd("pr-coordinator", r, [gen]), 0)

    def test_coordinator_carry_of_a_non_clean_head_exits_nonzero(self):
        self.verified = ""
        with self.assertRaises(SystemExit) as e:
            self.carry_cmd("pr-coordinator", FakeR(review_verdict="approve", review_sha=A, head=B))
        self.assertIn("not a clean merge", str(e.exception))


def rows(**states):
    return [{"name": k.replace("_", "-"), "state": v} for k, v in states.items()]


class RedRefresh(Base):
    """The REST check rows (pr_state.pr_rollup) are faked: None is a read that failed."""
    def fake_rows(self, value):
        self.addCleanup(setattr, LG, "_rollup", LG._rollup)
        LG._rollup = lambda n, head=None: value

    def refresh(self, old_fails="smoke-test"):
        new = {"ci": "red"}
        ci = LG.refresh_red("7", {"fails": old_fails}, new)
        return ci, new

    def test_gh_error_keeps_red_and_the_known_failures(self):
        self.fake_rows(None)
        self.assertEqual(LG.failing("7"), None)
        self.assertEqual(self.refresh(), ("red", {"ci": "red", "fails": "smoke-test"}))

    def test_startup_failure_and_action_required_are_failures_not_cancelled(self):
        self.fake_rows(rows(ci_gate="STARTUP_FAILURE", deploy="ACTION_REQUIRED"))
        self.assertEqual(self.refresh(), ("red", {"ci": "red", "fails": "ci-gate,deploy"}))
        self.assertTrue(all(c in LG.FAIL_STATES for c in ("STARTUP_FAILURE", "ACTION_REQUIRED")))

    def test_only_cancelled_checks_downgrade_to_none(self):
        self.fake_rows(rows(a="CANCELLED", b="SUCCESS"))
        self.assertEqual(self.refresh(), ("none", {"ci": "none", "fails": ""}))

    def test_empty_failures_without_a_positive_cancelled_only_rollup_stay_red(self):
        for value in (None, [], rows(a="SUCCESS"), rows(a="CANCELLED", b="PENDING")):
            self.fake_rows(value)
            self.assertEqual(self.refresh()[0], "red", value)

    def test_update_pr_persists_the_refreshed_ci(self):
        self.fake_rows(None)
        r = FakeR()
        r.h["lg:pr:7"] = {}
        p = {"number": 7, "title": "t", "headRefOid": B,
             "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE"}}}]}}
        LG.update_pr(r, p)
        self.assertEqual(r.hgetall("lg:pr:7")["ci"], "red")


class HoldsFormat(Base):
    """safe-merge skips a held PR with `grep -q "^pr:N "` over `ledger holds`: pin that row shape."""
    def holds(self, r):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            LG.cmd_holds(r, None)
        return buf.getvalue()

    def grep(self, text, n):
        pipeline = f'grep -v "^pr:{n} *QUEUE:" | grep -q "^pr:{n} "'
        return subprocess.run(["bash", "-c", pipeline], input=text, text=True).returncode == 0

    def test_pr_hold_row_matches_the_safe_merge_grep_exactly(self):
        r = FakeR()
        r.h["lg:hold:pr:123"] = {"reason": "red, in rework", "by": "someone", "since": "1"}
        out = self.holds(r)
        self.assertTrue(out.startswith("pr:123 "), out)
        self.assertTrue(self.grep(out, 123))
        self.assertFalse(self.grep(out, 12))               # prefix of another number is not a hold
        self.assertFalse(self.grep(out, 1234))

    def test_a_queue_row_alone_is_not_a_hold(self):
        self.assertFalse(self.grep("pr:5          QUEUE: 1. a → 2. b\n", 5))


class StaleCi(Base):
    def d(self, **kw):
        return {"state": "OPEN", "head": B, "ci": "red", "ci_sha": A, "ci_ts": "100", "review_verdict": "approve",
                "review_sha": B, "review_ts": "200", **kw}

    def test_result_for_an_older_head_than_the_approved_one_is_stale(self):
        self.assertEqual(LG.ci_label(self.d()), "stale")
        self.assertEqual(LG.ci_label(self.d(ci="incomplete")), "stale")
        self.assertIn(" stale ", LG.row(FakeR(), 7, self.d()))
        self.assertNotIn("fails:", LG.row(FakeR(), 7, self.d(fails="smoke-test")))

    def test_result_at_the_approved_head_keeps_its_state(self):
        self.assertEqual(LG.ci_label(self.d(ci_sha=B)), "red")

    def test_ci_newer_than_the_approve_is_not_stale(self):
        self.assertEqual(LG.ci_label(self.d(ci_ts="300")), "red")

    def test_ci_older_than_the_carried_head_is_stale(self):
        d = self.d(review_sha=A, carried_sha=B, carried_ts="200")
        self.assertEqual(LG.ci_label(d), "stale")
        self.assertEqual(LG.ci_label({**d, "ci_sha": B}), "red")

    def test_no_approve_no_stale(self):
        self.assertEqual(LG.ci_label(self.d(review_verdict="blocked")), "red")


class RealLoader(unittest.TestCase):
    """The real SourceFileLoader load of pr-coordinator; only its gh/git helpers are patched."""
    def setUp(self):
        self.mod = LG._load_pr_coordinator()
        self.parents, self.merged_ok, self.main_diff, self.side_diff = f"{A},{M}", True, b"d", b"d"
        self.mod.sh = self.fake_sh
        self.mod.merges_only_main = lambda others: self.merged_ok
        self.mod._fetch_commit = lambda sha, pr=None: True
        self.mod._merge_diff = lambda args, exclude=(): self.main_diff if len(args) == 2 else self.side_diff
        orig = LG._load_pr_coordinator
        LG._load_pr_coordinator = lambda: self.mod
        self.addCleanup(setattr, LG, "_load_pr_coordinator", orig)

    def fake_sh(self, *cmd, check=False):
        return A if cmd[2].endswith(A) else self.parents

    def test_merge_diff_itself_rejects_a_non_generated_exclude(self):
        fresh = importlib.machinery.SourceFileLoader("pc_fresh", str(Path(PATH).with_name("pr-coordinator")))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc_fresh", fresh))
        fresh.exec_module(mod)
        with self.assertRaises(ValueError):
            mod._merge_diff(["a", "b"], (":(top)README.md",))

    def test_clean_merge_returns_main_parent(self):
        self.assertEqual(LG.clean_merge_carry(A, B, "7"), M)

    def test_extra_change_or_foreign_parent_is_not_clean(self):
        self.main_diff = b"extra"
        self.assertEqual(LG.clean_merge_carry(A, B, "7"), "")
        self.main_diff, self.merged_ok = b"d", False
        self.assertEqual(LG.clean_merge_carry(A, B, "7"), "")
        self.merged_ok, self.parents = True, f"{M},{A}"
        self.assertEqual(LG.clean_merge_carry(A, B, "7"), "")


class LoaderFailure(unittest.TestCase):
    def test_load_exception_fails_closed_with_clear_message(self):
        import os
        old = os.environ.get("PR_COORDINATOR_WIDTH")
        os.environ["PR_COORDINATOR_WIDTH"] = "not-a-number"
        self.addCleanup(lambda: os.environ.pop("PR_COORDINATOR_WIDTH") if old is None
                        else os.environ.__setitem__("PR_COORDINATOR_WIDTH", old))
        with self.assertRaises(SystemExit) as cm:
            LG._load_pr_coordinator()
        self.assertTrue(str(cm.exception.code).startswith("ledger carry: cannot load pr-coordinator: "))


if __name__ == "__main__":
    unittest.main()
