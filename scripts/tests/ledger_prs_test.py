"""ledger prs (pr_state): the canonical per-PR record, its closed enums, one-line rows, --json schema, buckets, the TTL
cache with an age marker. Fakes only: no redis, no gh, no git."""
import contextlib, importlib.machinery, importlib.util, io, json, tempfile, types, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
DOC = SCRIPTS.parent / "docs" / "pr-state.md"


def load(name, file):
    loader = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / file))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


PS, LG = load("pr_state_under_test", "pr_state.py"), load("ledger_prs_under_test", "ledger")
H = lambda c: c * 40
BOT = "github-actions[bot]"


def commit(oid, bot=False, parents=1):
    who = BOT if bot else "mrveiss"
    return {"oid": oid, "parents": [H("0")] * parents, "author": who, "committer": who}


def pr(n, head="a", commits=None, mergeable="MERGEABLE", threads="0", proofs="ok", draft=False, files=("x.py",),
       coderabbit=None):
    extra = {"coderabbit": coderabbit} if coderabbit else {}
    return {**extra, "number": n, "title": "Unit & Integration Tests gate", "head": H(head), "mergeable": mergeable,
            "draft": draft, "threads": threads, "files": list(files), "proofs": proofs,
            "commits": commits if commits is not None else [commit(H(head))]}


def stack(sid, members, run_id=1, **extra):
    return {"id": sid, "run_id": run_id, "prs": [{"pr": n, "head": H(h)} for n, h in members], **extra}


GOOD = {"review_verdict": "approve", "review_sha": H("a")}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._cache = PS.CACHE
        PS.CACHE = Path(self.tmp.name) / "cache.json"
        self.addCleanup(setattr, PS, "CACHE", self._cache)
        self.sl = types.SimpleNamespace(GENERATED_FILES=("openapi.json",), STATE=Path(self.tmp.name))
        self._sl = PS.stack_land
        PS.stack_land = lambda: self.sl
        self.addCleanup(setattr, PS, "stack_land", self._sl)

    def state(self, p, rv=None, stacks=(), runs=None, verify=lambda s, ps: True):
        return PS.state_of(p, rv if rv is not None else dict(GOOD), "alice", list(stacks), runs or {}, verify, 0)


class Ci(Base):
    def test_never_in_a_stack_is_none(self):
        s = self.state(pr(1))
        self.assertEqual((s.ci, s.ci_stack), ("none", "-"))

    def test_running_green_red_for_the_current_head(self):
        st = [stack("S1", [(1, "a")], run_id=9)]
        for run, want in ((["in_progress", "", []], "running"), (["completed", "success", []], "green"),
                          (["completed", "failure", ["smoke-test [failure]"]], "red")):
            self.assertEqual(self.state(pr(1), stacks=st, runs={"9": run}).ci, want)
        red = self.state(pr(1), stacks=st, runs={"9": ["completed", "failure", ["smoke-test [failure]"]]})
        self.assertEqual((red.ci_stack, red.ci_jobs), ("S1", ["smoke-test"]))

    def test_head_moved_since_the_stack_is_stale_unless_pure_sync(self):
        st = [stack("S1", [(1, "a")], run_id=9)]
        runs = {"9": ["completed", "success", []]}
        p = pr(1, head="b", commits=[commit(H("a")), commit(H("b"), bot=True, parents=2)])
        self.assertEqual(self.state(p, stacks=st, runs=runs).ci, "green")
        self.assertEqual(self.state(p, stacks=st, runs=runs, verify=lambda s, ps: False).ci, "stale")
        owner = pr(1, head="b", commits=[commit(H("a")), commit(H("b"))])
        self.assertEqual(self.state(owner, stacks=st, runs=runs).ci, "stale")

    def test_unreadable_run_is_unknown_with_a_reason_never_blank(self):
        s = self.state(pr(1), stacks=[stack("S1", [(1, "a")], run_id=9)], runs={})
        self.assertEqual(s.ci, "unknown:run-unreadable")

    def test_red_stack_names_jobs_only_for_the_ejected_member(self):
        bis = {"ejected": 2, "failing": {"2": ["code-quality [failure]"]}}
        st = [stack("S1", [(1, "a"), (2, "b")], run_id=9, bisect=bis)]
        runs = {"9": ["completed", "failure", []]}
        self.assertEqual(self.state(pr(2, "b"), stacks=st, runs=runs).ci_jobs, ["code-quality"])
        self.assertEqual(self.state(pr(1), stacks=st, runs=runs).ci_jobs, [])


class Review(Base):
    def test_exact_head_and_carried_and_sync_and_stale(self):
        self.assertEqual(self.state(pr(1)).review, "approve")
        carried = {**GOOD, "carried_sha": H("b")}
        self.assertEqual(self.state(pr(1, "b"), carried).review, "approve+carried")
        sync = pr(1, "b", [commit(H("a")), commit(H("b"), bot=True, parents=2)])
        self.assertEqual(self.state(sync).review, "approve+sync")
        self.assertEqual(self.state(sync, verify=lambda s, ps: False).review, "stale")
        owner = pr(1, "b", [commit(H("a")), commit(H("b"))])
        self.assertEqual(self.state(owner).review, "stale")

    def test_a_chain_of_bot_main_merges_of_any_length_is_sync(self):
        chain = [commit(H("a"))] + [commit(H(c), bot=True, parents=2) for c in "bcd"]
        p = pr(1, "d", chain)
        self.assertEqual(self.state(p).review, "approve+sync")
        seen = []
        self.state(p, verify=lambda s, ps: seen.append(s) or s != H("c"))
        self.assertEqual(seen, [H("b"), H("c")])          # every link is verified; the chain stops at the first bad one
        self.assertEqual(self.state(p, verify=lambda s, ps: s != H("c")).review, "stale")

    def test_blocked_none_and_approved_sha_outside_the_commit_window(self):
        self.assertEqual(self.state(pr(1), {"review_verdict": "blocked", "review_sha": H("a")}).review, "blocked")
        self.assertEqual(self.state(pr(1), {}).review, "none")
        far = pr(1, "b", [commit(H("c"), bot=True, parents=2), commit(H("b"), bot=True, parents=2)])
        self.assertEqual(self.state(far).review, "stale")


class Fields(Base):
    def test_gen_only_conflict_and_other_conflict(self):
        conflict = lambda files: self.state(pr(1, mergeable="CONFLICTING", files=files)).mergeable
        self.assertEqual(conflict(["openapi.json"]), "conflicting-gen-only")
        self.assertEqual(conflict(["openapi.json", "a.py"]), "conflicting")
        self.assertEqual(self.state(pr(1, mergeable="UNKNOWN")).mergeable, "unknown:mergeable-unknown")

    def test_ready_only_when_everything_holds_and_blockers_are_enumerated(self):
        self.assertEqual((self.state(pr(1)).ready, self.state(pr(1)).bucket), ("yes", "ready"))
        bad = self.state(pr(1, threads="2", proofs="unsigned", draft=True, mergeable="CONFLICTING"), {})
        every = ["review", "conflict", "threads", "proofs", "draft"]
        self.assertEqual((bad.ready, bad.blockers, bad.bucket), ("no", every, "review"))
        unk = self.state(pr(1, mergeable="UNKNOWN"))
        self.assertEqual((unk.ready, unk.bucket), ("no", "unknown"))


HEAD = H("a")
MADE = "2026-12-21T10:00:00Z"
NOW = PS._epoch_of(MADE) + 60            # one minute after the head commit


def node(contexts=(), reviews=(), made=MADE, truncated=False):
    """One GraphQL PR node: head `a`, CodeRabbit's signals as GitHub spells them (#179)."""
    return {"headRefOid": HEAD,
            "reviews": {"nodes": [{"author": {"login": a}, "commit": {"oid": o}} for a, o in reviews]},
            "headCommit": {"nodes": [{"commit": {"oid": HEAD, "committedDate": made, "statusCheckRollup": {
                "contexts": {"pageInfo": {"hasNextPage": truncated}, "nodes": list(contexts)}}}}]}}


class CodeRabbit(Base):
    def test_a_finished_check_on_a_truncated_rollup_is_not_landed(self):
        done = [{"context": "CodeRabbit", "state": "SUCCESS"}]
        self.assertEqual(PS.reviewer_state(node(done, truncated=True), NOW), "pending")

    """READY waits for CodeRabbit's review of the signed head to land, then re-reads the threads (#179)."""
    def test_a_review_naming_the_head_has_landed(self):
        self.assertEqual(PS.reviewer_state(node(reviews=[("coderabbitai", HEAD)]), NOW), "landed")

    def test_a_review_of_an_older_head_does_not_count(self):
        self.assertEqual(PS.reviewer_state(node(reviews=[("coderabbitai", H("9"))]), NOW), "pending")

    def test_someone_elses_review_does_not_count(self):
        self.assertEqual(PS.reviewer_state(node(reviews=[("alice", HEAD)]), NOW), "pending")

    def test_a_running_check_is_pending_a_finished_one_landed(self):
        running = [{"context": "CodeRabbit", "state": "PENDING"}]
        self.assertEqual(PS.reviewer_state(node(running), NOW + PS.CR_PENDING_MAX_S - 120), "pending")
        for done in ({"context": "CodeRabbit", "state": "SUCCESS"}, {"name": "CodeRabbit", "status": "COMPLETED"}):
            self.assertEqual(PS.reviewer_state(node([done]), NOW), "landed")
        self.assertEqual(PS.reviewer_state(node([{"name": "CodeRabbit", "status": "IN_PROGRESS"}]), NOW), "pending")

    def test_other_checks_say_nothing_about_the_reviewer(self):
        self.assertEqual(PS.reviewer_state(node([{"context": "ci", "state": "SUCCESS"}]), NOW), "pending")

    def test_a_finished_check_run_is_authoritative_whatever_its_conclusion(self):
        """A rate-limited review ends as a completed CodeRabbit CheckRun: no comment text is read (#179)."""
        for conclusion in ("SUCCESS", "NEUTRAL", "SKIPPED", "FAILURE", "CANCELLED"):
            done = {"name": "CodeRabbit", "status": "COMPLETED", "conclusion": conclusion}
            self.assertEqual(PS.reviewer_state(node([done]), NOW), "landed", conclusion)

    def test_a_check_stuck_queued_or_in_progress_is_capped_by_head_age(self):
        for status in ("QUEUED", "IN_PROGRESS"):
            stuck = node([{"name": "CodeRabbit", "status": status}])
            self.assertEqual(PS.reviewer_state(stuck, NOW), "pending")
            late = PS._epoch_of(MADE) + PS.CR_PENDING_MAX_S
            self.assertEqual(PS.reviewer_state(stuck, late), "landed")

    def test_a_truncated_rollup_page_without_the_check_is_never_read_as_landed(self):
        other = [{"context": "ci", "state": "SUCCESS"}]
        self.assertEqual(PS.reviewer_state(node(other, truncated=True), NOW + PS.CR_START_GRACE_S + 1), "pending")
        self.assertEqual(PS.reviewer_state(node(other, truncated=True), PS._epoch_of(MADE) + PS.CR_PENDING_MAX_S),
                         "landed")                                                  # the age cap still ends the wait

    def test_no_signal_waits_only_while_the_head_is_young(self):
        self.assertEqual(PS.reviewer_state(node(), NOW), "pending")
        self.assertEqual(PS.reviewer_state(node(), PS._epoch_of(MADE) + PS.CR_START_GRACE_S + 1), "landed")

    def test_a_signed_pr_with_a_pending_review_is_not_ready_until_it_lands_and_leaves_no_threads(self):
        waiting = self.state(pr(1, coderabbit="pending"))
        self.assertEqual((waiting.ready, waiting.blockers, waiting.bucket), ("no", ["coderabbit"], "coderabbit"))
        arrived = self.state(pr(1, coderabbit="landed", threads="1"))     # the thread created after the signature
        self.assertEqual((arrived.ready, arrived.blockers, arrived.bucket), ("no", ["threads"], "threads"))
        self.assertEqual(self.state(pr(1, coderabbit="landed", threads="0")).ready, "yes")

    def test_a_snapshot_cached_before_the_field_existed_is_not_held(self):
        self.assertEqual(self.state(pr(1)).ready, "yes")

    def test_slim_carries_the_reviewer_state(self):
        raw = {"number": 1, "title": "t", "headRefOid": HEAD, "mergeable": "MERGEABLE", "isDraft": False,
               "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []}, "files": {"nodes": []},
               "commits": {"nodes": []}, **node([{"context": "CodeRabbit", "state": "PENDING"}])}
        with mock.patch.object(PS.time, "time", return_value=NOW):     # slim reads the clock: pin it to the head's age
            self.assertEqual(PS.slim(raw, "ok")["coderabbit"], "pending")


class Ready(unittest.TestCase):
    """`ledger ready`: READY is CI-ready (CI runs only on the landing stack), and an unreadable snapshot is never
    reported as "nothing ready"."""
    class R:
        def hgetall(self, key): return {}

    def run_ready(self, states, note=""):
        ps = types.SimpleNamespace(pr_states=lambda *a, **k: (states, note))
        prs = [(str(s.pr), {"state": "OPEN"}) for s in states]
        out = io.StringIO()
        with mock.patch.object(LG, "_load_pr_state", return_value=ps), \
                mock.patch.object(LG, "all_prs", return_value=prs), \
                mock.patch.object(LG, "row", lambda r, n, d: f"#{n} row"), contextlib.redirect_stdout(out):
            rc = LG.cmd_ready(self.R(), None)
        return rc, out.getvalue()

    @staticmethod
    def st(n, ready="yes", ci="none"):
        return types.SimpleNamespace(pr=n, ready=ready, ci=ci)

    def test_a_ready_pr_with_no_ci_yet_is_listed_and_a_red_stack_run_holds_it_back(self):
        rc, out = self.run_ready([self.st(1), self.st(2, ci="green"), self.st(3, ci="red"), self.st(4, ready="no")])
        self.assertEqual((rc, out.split()), (0, ["#1", "row", "#2", "row"]))

    def test_an_unreadable_snapshot_prints_its_reason_and_is_not_nothing_ready(self):
        rc, out = self.run_ready([], note="graphql rate limit low (12 left)")
        self.assertEqual(rc, 1)
        self.assertIn("graphql rate limit low", out)
        self.assertIn("not 'nothing ready'", out)

    def test_a_snapshot_with_no_open_prs_says_so_and_is_not_an_error(self):
        rc, out = self.run_ready([])
        self.assertEqual(rc, 0)
        self.assertIn("no open PRs", out)


class Output(Base):
    def states(self):
        mk = lambda n, **kw: self.state(pr(n, **kw))
        return [mk(30, threads="3"), mk(20), mk(10, mergeable="CONFLICTING"), mk(5)]

    def test_one_line_per_pr_no_whitespace_cells_header_and_footer(self):
        text = PS.render(self.states())
        lines = text.splitlines()
        self.assertEqual(len(lines), 4 + 2)
        self.assertTrue(lines[0].startswith("PR "))
        self.assertTrue(lines[-1].startswith("# 4 open PRs | buckets: ready=2"))
        widths = {len(l.split()) for l in lines[1:-1]}
        self.assertEqual(widths, {len(PS.TEXT_COLUMNS)})

    def test_order_is_ready_then_bucket_then_number(self):
        self.assertEqual([s.pr for s in PS.order(self.states())], [5, 20, 10, 30])
        self.assertEqual(PS.render(self.states(), plain=True).count("\n"), 3)

    def test_json_validates_against_the_schema_and_bad_records_do_not(self):
        for s in self.states():
            d = json.loads(json.dumps(PS.asdict(s)))
            PS.validate(d)
        d = PS.asdict(self.states()[0])
        for k, v in (("ci", "bluish"), ("review", ""), ("threads", "many"), ("pr", "7")):
            with self.assertRaises(ValueError):
                PS.validate({**d, k: v})
        with self.assertRaises(ValueError):
            PS.validate({k: v for k, v in d.items() if k != "ready"})
        PS.validate({**d, "ci": "unknown:run-unreadable"})

    def test_docs_name_every_enum_value_and_the_script_links_the_doc(self):
        text = DOC.read_text(encoding="utf-8")
        for vals in (PS.CI_STATES, PS.REVIEW_STATES, PS.MERGE_STATES, PS.PROOF_STATES, PS.BUCKETS, PS.REASONS):
            for v in vals:
                self.assertIn(v, text)
        self.assertIn("docs/pr-state.md", (SCRIPTS / "ledger").read_text(encoding="utf-8"))


class Cache(Base):
    def setUp(self):
        super().setUp()
        self.calls = []
        self.fail = False
        self._f = PS.fetch_snapshot
        PS.fetch_snapshot = self.fetch
        self.addCleanup(setattr, PS, "fetch_snapshot", self._f)

    def fetch(self, repo, seen):
        self.calls.append(repo)
        return (None, "gh failed") if self.fail else ({"1": pr(1)}, "")

    def test_fresh_within_ttl_is_not_refetched_and_age_is_shown(self):
        PS.snapshot("r")
        _, age, note = PS.snapshot("r")
        self.assertEqual((len(self.calls), note), (1, ""))
        c = PS.cache_load()
        c["ts"] -= 50
        PS.cache_save(c)
        self.assertGreaterEqual(PS.snapshot("r")[1], 50)

    def test_failed_refetch_serves_the_cache_with_its_age_and_a_note(self):
        PS.snapshot("r")
        c = PS.cache_load()
        c["ts"] -= PS.TTL + 30
        PS.cache_save(c)
        self.fail = True
        prs, age, note = PS.snapshot("r")
        self.assertEqual((list(prs), age >= PS.TTL + 30, "gh failed" in note), (["1"], True, True))

    def test_no_cache_and_no_github_is_empty_with_a_note(self):
        self.fail = True
        self.assertEqual(PS.snapshot("r")[0], {})


class Command(Base):
    def setUp(self):
        super().setUp()
        for n in ("snapshot", "stack_states"):
            self.addCleanup(setattr, PS, n, getattr(PS, n))
        PS.snapshot = lambda repo, refresh=False: ({"1": pr(1), "2": pr(2, threads="1")}, 7, "")
        PS.stack_states = lambda: []
        for obj, n, v in ((LG, "_load_pr_state", lambda: PS), (LG, "pr_owner", lambda r, n: "alice")):
            self.addCleanup(setattr, obj, n, getattr(obj, n))
            setattr(obj, n, v)

    def run_prs(self, **kw):
        a = types.SimpleNamespace(batch=None, owner=None, all=False, attention=False, json=False, bucket=None,
                                  plain=False, legend=False, refresh=False)
        vars(a).update(kw)
        r = types.SimpleNamespace(hgetall=lambda k: dict(GOOD) if k.endswith(":1") else {}, hget=lambda k, f: None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            LG.cmd_prs(r, a)
        return out.getvalue()

    def test_text_has_header_rows_footer_and_the_snapshot_age(self):
        lines = self.run_prs().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertIn("7s", lines[1])
        self.assertIn("ready=1", lines[-1])

    def test_json_one_validated_object_per_pr_in_order(self):
        data = json.loads(self.run_prs(json=True))
        self.assertEqual([(d["pr"], d["bucket"]) for d in data], [(1, "ready"), (2, "review")])
        for d in data:
            PS.validate(d)

    def test_attention_lists_only_threads_or_conflict(self):
        PS.snapshot = lambda repo, refresh=False: ({"1": pr(1), "2": pr(2, threads="1"),
                                                    "3": pr(3, mergeable="CONFLICTING")}, 0, "")
        self.assertEqual([d["pr"] for d in json.loads(self.run_prs(json=True, attention=True))], [2, 3])

    def test_bucket_filter_and_legend(self):
        self.assertEqual([d["pr"] for d in json.loads(self.run_prs(json=True, bucket="review"))], [2])
        self.assertIn("unknown:<reason>", self.run_prs(legend=True))


if __name__ == "__main__":
    unittest.main()
