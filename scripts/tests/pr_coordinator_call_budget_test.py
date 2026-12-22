"""pr-coordinator #117: a tick's gh call count stays under the budget (api_calls= on the summary line) and every
decision it makes is unchanged. A fake gh counts the calls of a 150-PR fixture through the real fetch_prs,
prefetch_reads and per-PR pass; the decisions are compared with a golden file recorded from the code before the
caches existed (fixtures/call_budget_golden.json)."""
import importlib.machinery, importlib.util, json, os, re, tempfile, unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
PATH = os.environ.get("PR_COORDINATOR_UNDER_TEST", str(HERE.parent / "pr-coordinator"))   # the golden run uses the old script
loader = importlib.machinery.SourceFileLoader("pr_coordinator_call_budget", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_call_budget", loader))
loader.exec_module(PC)

GOLDEN = HERE / "fixtures" / "call_budget_golden.json"
SHARD_LOG = (HERE / "fixtures" / "python_suite_shard_failure.log").read_text(encoding="utf-8")
BUDGET, N_PRS, MAIN = 1000, 150, "9" * 40
sha = lambda n, k="a": f"{k}{n:039x}"[:40]


def kind_of(n):
    """The PR mix: plain, stale-review (carry reads), merge-of-main heads, lint red, shard-only red, forks."""
    if n <= 40:
        return "carry"            # approved at an older sha, head is a plain commit on top
    if n <= 60:
        return "merge"            # head is a merge of the approved head and a commit not in main
    if n <= 70:
        return "lint"             # one non-infra red check
    if n <= 125:
        return "shard"            # eight python-suite shards red, a log outside the PR's files
    if n <= 135:
        return "fork"             # fork head, maintainer edits off: behind-main measurement
    if n <= 140:
        return "forknochecks"     # fork head with no check runs: Actions run lookup
    return "plain"


def ctx(name, cid, concl="FAILURE"):
    return {"name": name, "status": "COMPLETED", "conclusion": concl, "startedAt": "2026-12-20T00:00:00Z",
            "databaseId": cid, "checkSuite": {"workflowRun": {"workflow": {"name": "CI"}}}}


def contexts(n):
    k = kind_of(n)
    if k == "lint":
        return [ctx("lint", 1000 + n), ctx("build", 5000 + n, "SUCCESS")]
    if k == "shard":
        return [ctx(f"python-suite (shard {i}/8)", 20000 + n * 10 + i) for i in range(1, 9)]
    return [] if k == "forknochecks" else [ctx("build", 5000 + n, "SUCCESS")]


def light_pr(n):
    fork = kind_of(n) in ("fork", "forknochecks")
    return {"number": n, "title": f"t{n}", "createdAt": "2026-12-01T00:00:00Z", "updatedAt": "2026-12-20T00:00:00Z",
            "isDraft": False, "body": "", "changedFiles": 3, "headRefName": f"issue-{n}", "headRefOid": sha(n),
            "baseRefName": "main", "headRepository": {"nameWithOwner": "x/fork" if fork else PC.REPO},
            "isCrossRepository": fork, "maintainerCanModify": not fork, "mergeStateStatus": "CLEAN",
            "mergeable": "MERGEABLE", "milestone": None, "author": {"login": "a"}, "labels": {"nodes": []}}


class FakeR:
    """Redis stand-in: every PR carries an approve recorded at its own review sha (a different one for `carry`/`merge`)."""
    def hgetall(self, key):
        if not key.startswith("lg:pr:"):
            return {}
        n = int(key.rsplit(":", 1)[1])
        return {"review_verdict": "approve", "review_sha": sha(n, "b") if n <= 60 else sha(n)}

    def exists(self, key):
        return False

    def hget(self, key, field):
        return None


class FakeLedger:
    def alive(self, r, name):
        return "unknown"


class FakeGh:
    """Counts every gh invocation like count_call does and answers the REST reads the tick makes."""
    def __init__(self):
        self.by_site = {}

    def hit(self, site):
        self.by_site[site] = self.by_site.get(site, 0) + 1
        PC.count_call(("gh",))

    def gql(self, query, **var):
        self.hit("graphql")
        if "pullRequests(" in query:
            return {"repository": {"pullRequests": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                                    "nodes": [light_pr(n) for n in range(1, N_PRS + 1)]}}}
        out = {}
        for n in map(int, re.findall(r"p(\d+):pullRequest", query)):
            node = {"reviewThreads": {"nodes": []},
                    "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": contexts(n)}}}}]}}
            out[f"p{n}"] = node
        return {"repository": out}

    def url(self, cmd):
        return next((c for c in cmd if c.startswith("repos/")), "")

    def answer(self, cmd):
        u = self.url(cmd)
        if u.endswith("commits/main"):
            return "main", MAIN
        m = re.match(r"repos/[^/]+/[^/]+/commits/(\w+)$", u)
        if m:
            return "commit", self.commit(m.group(1), cmd[-1])
        if "/compare/" in u:
            return "compare", "diverged" if cmd[-1] == ".status" else "3"
        if u.endswith("/annotations"):
            return "annotations", ""
        if "/actions/jobs/" in u and u.endswith("/logs"):
            return "job-log", SHARD_LOG
        if "/actions/jobs/" in u:
            return "job-run", "777"
        if "/actions/runs/" in u:
            return "run-path", ".github/workflows/ci.yml"
        if "/actions/runs" in u:
            return "runs", ""
        return "other:" + u.split("/", 3)[-1].split("?")[0], ""

    def commit(self, full, jq):
        n = int(full[1:], 16)
        parents = [sha(n, "b"), sha(n, "d")] if 40 < n <= 60 and full[0] == "a" else [sha(n, "c")]
        if jq == ".sha":
            return full
        if jq.startswith(".parents"):
            return ",".join(parents)
        return "\t".join([full, ",".join(parents), "3", "subject"])

    def sh(self, *cmd, **kw):
        if cmd[0] != "gh":
            return ""
        site, out = self.answer(cmd)
        self.hit(site)
        return out

    def sh_rc(self, *cmd, **kw):
        if cmd[0] != "gh":
            return 0, "", ""
        site, out = self.answer(cmd)
        self.hit(site)
        return 0, ("src/a.py" if site.startswith("other:") and "/files" in cmd[2] else out), ""


def decisions(prs, log, attention, eligible):
    rows = [[p["number"], p["why"], p["red"], p["active"], p.get("owner")] for p in prs]
    return {"rows": rows, "eligible": eligible, "attention": sorted(f"{a['pr']}:{a['kind']}" for a in attention),
            "log": sorted(line for line in log if not line.startswith("rate-limit"))}


def run_tick(gh, state, seen):
    """One dry tick over the fixture through the real read phase and per-PR pass; (decisions, gh calls)."""
    PC.TICK.clear()
    PC._REVIEW_MEMO.clear()
    PC._DRAFT_CACHE.clear()
    PC.tick_clock_start()
    log, attention, eligible = [], [], []
    with mock.patch.multiple(PC, STATE=Path(state), sh=gh.sh, sh_rc=gh.sh_rc, gql=gh.gql, DRY=True, LOW_QUOTA=False,
                             READ_WORKERS=4, _fetch_commit=lambda *a, **k: False,
                             _force_push_times=lambda n: (True, [])), \
            mock.patch.object(PC, "ledger_mod", return_value=FakeLedger()), mock.patch.object(PC, "PREFLIGHT", False):
        PC._REDIS[:] = [FakeR()]
        prs = PC.fetch_prs()
        PC.TICK["pace"] = {"left": 99, "used": 0, "deferred": set()}
        ctx_ = ({}, {p["number"] for p in prs})
        PC.prefetch_reads(prs, FakeR(), ctx_[0], ctx_[1], seen, log)
        PC.pr_pass_all(prs, FakeR(), FakeLedger(), ctx_, seen, log, attention, eligible)
        PC.facts_flush()
    return decisions(prs, log, attention, eligible), PC.API_CALLS["n"]


class CallBudget(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        PC._FACTS.update(d=None, dirty=False)
        self.addCleanup(PC._REDIS.clear)

    def ticks(self, count):
        seen, out = {}, []
        for _ in range(count):
            gh = FakeGh()
            dec, calls = run_tick(gh, self.tmp.name, seen)
            out.append((dec, calls, gh.by_site))
            PC._FACTS.update(d=None, dirty=False)   # a new process: the facts come back from the state directory
        return out

    def test_a_150_pr_tick_stays_under_the_call_budget(self):
        for i, (_, calls, sites) in enumerate(self.ticks(3), 1):
            self.assertLess(calls, BUDGET, f"tick {i}: {calls} gh calls: {sorted(sites.items(), key=lambda x: -x[1])[:6]}")

    def test_the_fixture_exercises_every_repeated_read(self):
        sites = self.ticks(1)[0][2]
        for want in ("graphql", "annotations", "job-log", "job-run", "commit", "compare", "runs"):
            self.assertGreater(sites.get(want, 0), 0, f"fixture never reaches {want}: {sites}")

    def test_a_second_tick_repeats_no_immutable_read(self):
        (_, first, s1), (_, second, s2) = self.ticks(2)
        for site in ("annotations", "job-log", "job-run", "run-path", "commit"):
            self.assertEqual(s2.get(site, 0), 0, f"{site} repeated on tick 2: {s1.get(site)} -> {s2.get(site)}")
        self.assertLess(second, first)

    def test_decisions_equal_the_pre_cache_golden_on_a_cold_and_a_warm_tick(self):
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        cold, warm = [json.loads(json.dumps(d)) for d, _, _ in self.ticks(2)]
        self.assertEqual(cold, golden, "cold tick: every verdict, page and log line")
        for key in ("rows", "eligible"):      # pages and log lines are once per head by design: a warm tick repeats none
            self.assertEqual(warm[key], golden[key], f"warm tick: {key}")


if __name__ == "__main__":
    unittest.main()
