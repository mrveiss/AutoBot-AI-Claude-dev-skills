"""pr_state: the ONE canonical per-PR state record (schema, sources, accessor) behind `ledger prs`.

Docs and legend: docs/pr-state.md (the same enums are printed by `ledger prs --legend`).

SYSTEM OF RECORD per field; everything else is a projection rebuilt on every read, never persisted as truth:
  head, mergeable, threads, draft  GitHub (one GraphQL query for all open PRs; the cache only holds that snapshot)
  review                           the ledger review log (lg:pr:<n> review_* / carried_* hashes) + a pure-sync check
                                   (stack-land.pure_sync_merge) for bot main-sync commits after the approved sha
  ci                               stack-land stack state files (STATE/<id>.json) + the stack run on GitHub
  proofs                           pr-coordinator.proof_status (the proof-check gate itself)
  owner, batch, merger             the ledger hashes
  ready, bucket, blockers          derived from the fields above (never stored)
Every status value is a member of a closed set below, or `unknown:<reason>` (reason from REASONS); never blank.
"""
import calendar, fcntl, importlib.machinery, importlib.util, json, os, re, shutil, subprocess, sys, time
from dataclasses import asdict, dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = Path(os.environ.get("LEDGER_PRS_CACHE", str(Path.home() / ".claude/state/ledger/prs-cache.json")))
TTL = int(os.environ.get("LEDGER_PRS_TTL", "120"))                  # seconds a GitHub snapshot is served as is
MIN_RATE = int(os.environ.get("LEDGER_PRS_MIN_RATE", "300"))        # graphql points left below which the cache is kept
PAGE = int(os.environ.get("LEDGER_PRS_PAGE", "25"))                 # PRs per GraphQL page (bounds the node cost)
RUN_LOOKUPS = int(os.environ.get("LEDGER_PRS_RUN_LOOKUPS", "10"))   # single-run REST lookups after the one list call
BOT = "github-actions[bot]"
RED = ("failure", "timed_out", "startup_failure", "action_required")
SHA = re.compile(r"^[0-9a-f]{7,40}$")
# Contexts that go red BECAUSE a PR is parked (ci-dispatch-watchdog fails any head with no executed CI, and after
# AutoBot-AI #23032 posts success): a parking artifact, never a CI verdict. The ONE declaration; pr-coordinator and
# ledger both read it from here.
# STACK_CONTEXT is stack-land's per-PR "which stack is processing me" status (#348): informational, same rule.
STACK_CONTEXT = "stack-ci"
PARKING_ARTIFACTS = {"ci-dispatch-watchdog", STACK_CONTEXT}

# ---- THE schema: closed sets for every status column --------------------------------------------
CI_STATES = ("none", "running", "green", "red", "stale", "cancelled")
REVIEW_STATES = ("approve", "approve+carried", "approve+sync", "stale", "blocked", "none")
MERGE_STATES = ("mergeable", "conflicting", "conflicting-gen-only")
PROOF_STATES = ("ok", "missing", "unsigned")
READY_STATES = ("yes", "no")
BLOCKERS = ("review", "conflict", "threads", "coderabbit", "proofs", "draft", "unknown")   # bucket order after `ready`
BUCKETS = ("ready",) + BLOCKERS
REASONS = ("snapshot-unavailable", "proof-check-failed", "mergeable-unknown", "run-unreadable", "no-run-recorded")
ENUMS = {"ci": CI_STATES, "review": REVIEW_STATES, "mergeable": MERGE_STATES, "proofs": PROOF_STATES,
         "ready": READY_STATES, "bucket": BUCKETS}
UNKNOWN = re.compile(r"^unknown:(%s)$" % "|".join(REASONS))


def unknown(reason) -> str:
    return f"unknown:{reason}"


@dataclass
class PRState:
    """One open PR. Field order is the text column order (owner/batch/merger/age_s last); see docs/pr-state.md."""
    pr: int
    head: str                  # GitHub: head sha, 9 chars
    ci: str                    # CI_STATES | unknown:<reason>       stack-land stack state + the stack run
    ci_stack: str              # stack id the ci value is about, "-" for none/stale
    ci_jobs: list = field(default_factory=list)    # failing jobs attributed to THIS PR (data, --json only)
    review: str = "none"       # REVIEW_STATES                       ledger review log (+ pure-sync check)
    review_sha: str = "-"      # the approved/blocked sha (9 chars), "-" when none
    mergeable: str = "unknown:mergeable-unknown"   # MERGE_STATES | unknown:<reason>   GitHub (+ GENERATED_FILES)
    threads: str = "0"         # GitHub: unresolved review threads, "100+" when the first page is full
    proofs: str = "missing"    # PROOF_STATES | unknown:<reason>     pr-coordinator.proof_status
    ready: str = "no"          # READY_STATES                        derived
    blockers: list = field(default_factory=list)   # subset of BLOCKERS                               derived
    bucket: str = "unknown"    # BUCKETS                             derived: ready, else the first blocker kind
    owner: str = "-"           # ledger
    batch: str = "-"           # ledger
    merger: str = "-"          # ledger
    age_s: int = 0             # seconds since the GitHub snapshot behind head/mergeable/threads/proofs was read
    title: str = ""            # GitHub (--json only)


FIELDS = tuple(PRState.__dataclass_fields__)
TEXT_COLUMNS = ("pr", "head", "ci", "review", "mergeable", "threads", "proofs", "ready", "bucket", "owner", "batch",
                "merger", "age_s")


def validate(d) -> None:
    """Raise ValueError unless dict `d` is exactly a PRState: every field present and typed, status values in their
    closed set (or `unknown:<reason>`), no blank anywhere (title excepted)."""
    if set(d) != set(FIELDS):
        raise ValueError(f"fields differ: missing {sorted(set(FIELDS) - set(d))}, extra {sorted(set(d) - set(FIELDS))}")
    for k, v in d.items():
        ok = isinstance(v, int) if k in ("pr", "age_s") else isinstance(v, list) if k in ("ci_jobs", "blockers") \
            else isinstance(v, str) and (v or k == "title")
        if not ok:
            raise ValueError(f"{k}={v!r}: wrong type or blank")
    for k, allowed in ENUMS.items():
        if d[k] not in allowed and not UNKNOWN.match(d[k]):
            raise ValueError(f"{k}={d[k]!r} is not one of {allowed} or unknown:<reason>")
    if not re.fullmatch(r"\d+|100\+", d["threads"]):
        raise ValueError(f"threads={d['threads']!r}")
    if any(b not in BLOCKERS for b in d["blockers"]):
        raise ValueError(f"blockers={d['blockers']!r}")


# ---- the shared pure definitions: ledger and pr-coordinator call these, neither keeps its own copy (#162) ----
def covers_head(rv, head) -> str:
    """Which recorded review sha covers `head`, whatever the verdict: "carried" (a recorded clean-merge carry, checked
    first), "reviewed" (the reviewed sha), or "". `rv` is the ledger hash of the PR."""
    carried, sha = rv.get("carried_sha") or "", rv.get("review_sha") or ""
    if carried and head.startswith(carried):
        return "carried"
    return "reviewed" if sha and head.startswith(sha) else ""


def approved_at(rv, head) -> bool:
    """The recorded verdict is approve and a recorded sha (carry first) covers `head`."""
    return rv.get("review_verdict") == "approve" and bool(covers_head(rv, head))


def blocked_at(rv, head) -> bool:
    """The recorded verdict is blocked at exactly this head (a block at an older head says nothing about this one)."""
    return rv.get("review_verdict") == "blocked" and head.startswith(rv.get("review_sha", "-"))


def approved_sha(rv) -> str:
    """The head the approve covers now: the carried head if a clean-merge carry is recorded, else the reviewed one."""
    return rv.get("carried_sha") or rv.get("review_sha") or ""


def review_gate(rv, head) -> str:
    """The pure half of the coordinator's review check: "approved" (an approve whose recorded sha covers `head`),
    "carry" (an approve that does not cover `head` yet: the gh-backed carry checks decide), "no" (no approve)."""
    if rv.get("review_verdict") != "approve":
        return "no"
    return "approved" if approved_at(rv, head) else "carry"


def mergeable(p) -> bool:
    """GitHub says the PR can merge now (`mergeable` as GitHub spells it, on a coordinator or a snapshot PR)."""
    return (p.get("mergeable") or "") == "MERGEABLE"


def conflicting(p) -> bool:
    """GitHub says the PR cannot merge cleanly (`mergeable` as GitHub spells it, on a coordinator or a snapshot PR)."""
    return (p.get("mergeable") or "") == "CONFLICTING"


def mergeability_unknown(p) -> bool:
    return p.get("mergeable") == "UNKNOWN"


def threads_open(threads) -> bool:
    """True when `threads` (a count string, or "100+" for a full first page) means unresolved review threads."""
    return threads == "100+" or int(threads or 0) > 0


def recorded_ci(d) -> str:
    """The poller's recorded ci, `stale` when it was recorded for an older head than the approved one: the approve (or
    its carry) came after the poller last saw the PR, so that result says nothing about the approved head."""
    ci, ci_sha, ap = d.get("ci", "?"), d.get("ci_sha") or "", approved_sha(d)
    if d.get("review_verdict") != "approve" or not ci_sha or not ap or ci_sha.startswith(ap) or ap.startswith(ci_sha):
        return ci
    approved_ts = max(float(d.get("review_ts") or 0), float(d.get("carried_ts") or 0))
    return "stale" if float(d.get("ci_ts") or 0) < approved_ts else ci


# CodeRabbit re-reviews every push and its threads arrive minutes after the commit (#179). A head is READY-eligible only
# once that review of THIS head has landed: its review, or its CodeRabbit check run finished. A finished check run is
# authoritative whatever its conclusion (a rate-limited review concludes there too); no comment text is matched.
# With no signal at all the review may not have started: wait while the head is younger than CR_START_GRACE_S, then
# none is coming. A check stuck QUEUED / IN_PROGRESS is capped by CR_PENDING_MAX_S so a head is never held forever.
# Both clocks run from the head commit's committedDate, which can PREDATE the push (a rebased or old commit), so a head
# pushed late may skip its grace; a held PR never waits longer than CR_PENDING_MAX_S either way.
CR_START_GRACE_S = int(os.environ.get("LEDGER_CR_START_GRACE_S", "900"))
CR_PENDING_MAX_S = int(os.environ.get("LEDGER_CR_PENDING_MAX_S", "3600"))
CR_NAME = "coderabbit"
CR_DONE_STATES = ("SUCCESS", "FAILURE", "ERROR")


def _cr(login) -> bool:
    return CR_NAME in (login or "").lower()


def _cr_context(node) -> str:
    """"landed" / "pending" for one status-rollup node of CodeRabbit, "" for any other check."""
    name = node.get("context") or node.get("name") or ""
    if not _cr(name):
        return ""
    done = node.get("state") in CR_DONE_STATES if "state" in node else node.get("status") == "COMPLETED"
    return "landed" if done else "pending"


def _epoch_of(iso) -> float:
    return calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))


def _head_commit(p) -> dict:
    return next(iter((p.get("headCommit") or {}).get("nodes") or [{}]), {}).get("commit") or {}


def _cr_states(commit) -> tuple:
    """(CodeRabbit check states at the head, rollup truncated). A truncated page that shows no CodeRabbit check says
    nothing: it must never be read as "landed"."""
    ctx = (commit.get("statusCheckRollup") or {}).get("contexts") or {}
    states = [x for x in (_cr_context(n or {}) for n in ctx.get("nodes") or []) if x]
    return states, bool((ctx.get("pageInfo") or {}).get("hasNextPage"))


def reviewer_state(p, now=None) -> str:
    """"landed" when CodeRabbit's review of the head of `p` (one GraphQL PR node) has finished: a review naming the
    head, or its finished check run. "pending" while it runs, has shown no sign yet on a head younger than
    CR_START_GRACE_S, or the rollup page was truncated; never past CR_PENDING_MAX_S of head age."""
    head = p["headRefOid"]
    if any(_cr((r.get("author") or {}).get("login")) and (r.get("commit") or {}).get("oid") == head
           for r in (p.get("reviews") or {}).get("nodes") or []):
        return "landed"
    commit = _head_commit(p)
    made = commit.get("committedDate") or ""
    age = ((now or time.time()) - _epoch_of(made)) if made else CR_PENDING_MAX_S
    states, truncated = _cr_states(commit)
    if "landed" in states and "pending" not in states and not truncated:
        return "landed"
    if age >= CR_PENDING_MAX_S:
        return "landed"
    if states or truncated:
        return "pending"
    return "pending" if age < CR_START_GRACE_S else "landed"


QUERY = ("query($endCursor:String){repository(owner:\"%s\",name:\"%s\")"
         "{pullRequests(states:OPEN,first:%d,after:$endCursor)"
         "{pageInfo{hasNextPage endCursor} nodes{number title headRefOid mergeable isDraft body createdAt "
         "reviewThreads(first:100){pageInfo{hasNextPage} nodes{isResolved}} "
         "reviews(last:30){nodes{author{login} commit{oid}}} "
         "headCommit:commits(last:1){nodes{commit{oid committedDate statusCheckRollup{contexts(first:60){"
         "pageInfo{hasNextPage} nodes{... on StatusContext{context state} "
         "... on CheckRun{name status conclusion}}}}}}} "
         "files(first:100){pageInfo{hasNextPage} nodes{path}} "
         "commits(last:50){nodes{commit{oid parents(first:3){nodes{oid}} author{name} committer{name}}}}}}}}")


def gh(*args, timeout=180):
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)


def load_script(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


_MODS = {}


def stack_land():
    """stack-land as a module: GENERATED_FILES, STATE and pure_sync_merge are used, never copied."""
    if "sl" not in _MODS:
        where = Path(os.environ.get("STACK_LAND_SCRIPTS") or HERE)
        _MODS["sl"] = load_script("stack_land_for_ledger", where / "stack-land")
        _MODS["sl"].note = lambda msg: None        # its stderr notes would break the one-line-per-PR output
    return _MODS["sl"]


def coordinator():
    """pr-coordinator as a module: proof_table_reason / proof_status are the one proof-check implementation."""
    if "pc" not in _MODS:
        _MODS["pc"] = load_script("pr_coordinator_for_ledger_prs", HERE / "pr-coordinator")
    return _MODS["pc"]


# ---- THE REST reader: one accessor for PR state (core quota, never GraphQL) ----------------------
# Per-invocation cache: a PR's record is read once; head-keyed reads (check-runs + statuses) once per (PR, head sha).
# A long-lived caller (ledger poll --loop) calls reset_cache() at the top of each cycle: check state moves at one head.
RUNNER = None                                      # tests inject a fake with gh()'s signature
_PULLS: dict = {}                                  # (repo, n) -> record
_ROLLUPS: dict = {}                                # (repo, n, head sha) -> [{"name", "state"}]


class PRStateError(RuntimeError):
    """A PR read that failed; the message already names the quota and reset time when it was a rate limit."""


def reset_cache() -> None:
    _PULLS.clear()
    _ROLLUPS.clear()


def forget(repo, n) -> None:
    """Drop PR n's cached record (its head moved, e.g. after update-branch); the next read goes to GitHub."""
    _PULLS.pop((repo, int(n)), None)
    for k in [k for k in _ROLLUPS if k[:2] == (repo, int(n))]:
        _ROLLUPS.pop(k)


def quota_of(text):
    """core | graphql | secondary for a rate-limit error text, None when the text is not a rate limit."""
    t = (text or "").lower()
    if "secondary rate limit" in t or "abuse detection" in t:
        return "secondary"
    if "rate limit" not in t:
        return None
    return "graphql" if "graphql" in t else "core"


def rate_limit_message(text):
    """'GitHub <quota> rate limit exceeded; resets <UTC time> (in Ns)' for a rate-limit text, else None.
    The reset comes from the free `rate_limit` endpoint; a secondary limit publishes none."""
    quota = quota_of(text)
    if not quota:
        return None
    if quota == "secondary":
        return "GitHub secondary rate limit exceeded; no reset time is published, retry after about a minute"
    out = (RUNNER or gh)("api", "rate_limit", "--jq", f".resources.{quota}.reset", timeout=30)
    reset = out.stdout.strip() if out.returncode == 0 else ""
    if not reset.isdigit():
        return f"GitHub {quota} rate limit exceeded; reset time unreadable"
    when = time.strftime("%H:%M:%SZ", time.gmtime(int(reset)))
    return f"GitHub {quota} rate limit exceeded; resets {when} (in {max(0, int(reset) - int(time.time()))}s)"


def rest(path, *extra, timeout=60) -> str:
    """stdout of `gh api <path>` (REST). Raises PRStateError naming the quota + reset on a rate limit."""
    out = (RUNNER or gh)("api", path, *extra, timeout=timeout)
    if out.returncode:
        err = (out.stderr or out.stdout or "").strip()
        raise PRStateError(rate_limit_message(err) or f"gh api {path.split('?')[0]} failed: {err[:200]}")
    return out.stdout


def _record(p) -> dict:
    """A REST pull as the record callers use (GraphQL-era field names, so call sites keep their shape)."""
    head, base = p["head"], p["base"]
    repo = head.get("repo") or {}
    state = "MERGED" if p.get("merged") or p.get("merged_at") else p["state"].upper()
    mergeable = {True: "MERGEABLE", False: "CONFLICTING"}.get(p.get("mergeable"), "UNKNOWN")
    return {"number": p["number"], "state": state, "isDraft": bool(p.get("draft")), "mergeable": mergeable,
            "headRefOid": head["sha"], "baseRefName": base["ref"], "title": p["title"], "headRefName": head["ref"],
            "headRepositoryOwner": {"login": (repo.get("owner") or head.get("user") or {}).get("login", "")},
            "isCrossRepository": repo.get("full_name") != (base.get("repo") or {}).get("full_name"),
            "labels": [{"name": x["name"]} for x in p.get("labels") or []],
            "mergeCommit": p.get("merge_commit_sha") or ""}


def pr_record(repo, n, fresh=False) -> dict:
    """PR n's record via `GET /pulls/N` (one core call per PR per invocation; `fresh` re-reads)."""
    key = (repo, int(n))
    if fresh or key not in _PULLS:
        _PULLS[key] = _record(json.loads(rest(f"repos/{repo}/pulls/{int(n)}")))
    return _PULLS[key]


def _run_state(status, conclusion) -> str:
    return conclusion.upper() if status == "completed" and conclusion else "PENDING"


def pr_rollup(repo, n, head=None) -> list:
    """[{"name", "state"}] for every check run and commit status at the head (`head` given: no PR read).
    state is the upper-cased conclusion / status state (SUCCESS, FAILURE, CANCELLED, ...); PENDING while unfinished."""
    head = head or pr_record(repo, n)["headRefOid"]
    key = (repo, int(n), head)
    if key not in _ROLLUPS:
        runs = rest(f"repos/{repo}/commits/{head}/check-runs?per_page=100", "--paginate", "--jq",
                    '.check_runs[]|[.name,.status,(.conclusion//"")]|@tsv', timeout=90)
        stat = rest(f"repos/{repo}/commits/{head}/status?per_page=100", "--jq",
                    ".statuses[]|[.context,.state]|@tsv")
        rows = [dict(zip(("name", "status", "conclusion"), l.split("\t") + ["", ""])) for l in runs.splitlines() if l]
        out = [{"name": r["name"], "state": _run_state(r["status"], r["conclusion"])} for r in rows]
        out += [{"name": c, "state": s.upper()} for c, s in (l.split("\t") for l in stat.splitlines() if l)]
        _ROLLUPS[key] = out
    return _ROLLUPS[key]


# ---- cache ----------------------------------------------------------------------------------------
def cache_load() -> dict:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def cache_save(c: dict) -> None:
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(c), encoding="utf-8")
        os.replace(tmp, CACHE)
    except OSError:
        pass                                         # a cache that cannot be written only costs a refetch


# ---- one GraphQL query for every open PR ----------------------------------------------------------
def slim(p, proof) -> dict:
    """What the view needs from one polled PR (the body is reduced to its proof verdict here, once per fetch)."""
    commits = [{"oid": c["commit"]["oid"], "parents": [x["oid"] for x in c["commit"]["parents"]["nodes"]],
                "author": (c["commit"].get("author") or {}).get("name") or "",
                "committer": (c["commit"].get("committer") or {}).get("name") or ""}
               for c in p["commits"]["nodes"]]
    truncated = (p["files"].get("pageInfo") or {}).get("hasNextPage")
    rt = p["reviewThreads"]
    unresolved = sum(1 for t in rt["nodes"] if not t["isResolved"])
    more = (rt.get("pageInfo") or {}).get("hasNextPage")
    return {"number": p["number"], "title": p["title"][:80], "head": p["headRefOid"],
            "mergeable": p.get("mergeable") or "UNKNOWN", "draft": bool(p.get("isDraft")),
            "threads": "100+" if more else str(unresolved), "coderabbit": reviewer_state(p),
            "files": None if truncated else [f["path"] for f in p["files"]["nodes"]],
            "commits": commits, "proofs": proof}


def proof_cell(p, seen) -> str:
    """ok | missing | unsigned | unknown, from the pr-coordinator proof gate (table check plus its exemption rule)."""
    try:
        pc = coordinator()
        reason = pc.proof_status({"number": p["number"], "headRefOid": p["headRefOid"], "body": p.get("body") or "",
                                  "createdAt": p.get("createdAt")}, seen)
    except (Exception, SystemExit):
        return unknown("proof-check-failed")
    if not reason:
        return "ok"
    return "unsigned" if ("not signed" in reason or "verdict is not" in reason) else "missing"


def graphql_remaining():
    out = gh("api", "rate_limit", "--jq", ".resources.graphql.remaining", timeout=30)
    return int(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip().isdigit() else None


def fetch_snapshot(repo, seen):
    """{number: slim PR} for every open PR in one paginated GraphQL query, or (None, why)."""
    left = graphql_remaining()
    if left is not None and left < MIN_RATE:
        return None, f"graphql rate limit low ({left} left)"
    q = QUERY % (*repo.split("/"), PAGE)
    out = gh("api", "graphql", "--paginate", "-f", "query=" + q, "--jq", ".data.repository.pullRequests.nodes[]|@json")
    if out.returncode:
        return None, rate_limit_message(out.stderr) or "gh failed: " + out.stderr.strip()[-120:]
    snap = {}
    for line in out.stdout.splitlines():
        p = json.loads(line)
        snap[str(p["number"])] = slim(p, proof_cell(p, seen))
    return snap, ""


def snapshot(repo, refresh=False):
    """(prs, age_s, note). Fresh within TTL; on a failed refetch the old snapshot is served WITH its age and a note."""
    c = cache_load()
    age = time.time() - c.get("ts", 0) if c.get("prs") and c.get("repo") == repo else None
    if age is not None and age < TTL and not refresh:
        return c["prs"], int(age), ""
    seen = c.setdefault("proof_seen", {}) if c.get("repo") == repo else {}
    snap, why = fetch_snapshot(repo, seen)
    if snap is None:
        return (c["prs"], int(age), why) if age is not None else ({}, 0, why)
    keep = c if c.get("repo") == repo else {}
    cache_save({**keep, "repo": repo, "ts": time.time(), "prs": snap, "proof_seen": seen})
    return snap, 0, ""


# ---- stack runs: the one source of CI ------------------------------------------------------------
def stack_states():
    """Every stack-land state file, newest first (ids are timestamps). Unreadable files are skipped, not guessed."""
    out = []
    for f in sorted(Path(stack_land().STATE).glob("2*.json"), reverse=True):
        try:
            st = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and st.get("id") and isinstance(st.get("prs"), list):
            out.append(st)
    return out


def fetch_runs(repo, ids, known):
    """{run id: [status, conclusion, [failing jobs]]} for `ids`: one list call, then at most RUN_LOOKUPS single reads.
    Completed runs never change, so a completed entry in `known` is final."""
    want = [i for i in ids if str(i) not in known or known[str(i)][0] != "completed"]
    if not want:
        return known
    out = gh("api", f"repos/{repo}/actions/workflows/ci.yml/runs?per_page=100", "--jq",
             ".workflow_runs[]|[.id,.status,(.conclusion//\"\")]|@tsv", timeout=60)
    found = {}
    for line in out.stdout.splitlines() if out.returncode == 0 else []:
        i, s, cc = (line.split("\t") + ["", ""])[:3]
        found[i] = [s, cc, known.get(i, ["", "", []])[2]]
    for i in [i for i in want if str(i) not in found][:RUN_LOOKUPS]:
        one = gh("api", f"repos/{repo}/actions/runs/{i}", "--jq", "[.status,(.conclusion//\"\")]|@tsv", timeout=30)
        if one.returncode == 0 and one.stdout.strip():
            s, cc = (one.stdout.strip().split("\t") + [""])[:2]
            found[str(i)] = [s, cc, []]
    merged = dict(known)
    for i in want:
        if str(i) in found:
            merged[str(i)] = found[str(i)]
    for i, v in merged.items():
        if v[0] == "completed" and v[1] in RED and not v[2] and int(i) in {int(w) for w in want}:
            jobs = gh("api", f"repos/{repo}/actions/runs/{i}/jobs?per_page=100", "--paginate", "--jq",
                      '.jobs[]|select(.conclusion=="failure" or .conclusion=="timed_out")|.name', timeout=60)
            v[2] = [j.strip() for j in jobs.stdout.splitlines() if j.strip()] if jobs.returncode == 0 else []
    return merged


# ---- pure-sync verification (stack-land's check, run in the verifier's OWN scratch repo) ---------
# #174: the verifier never touches stack-land's state lock or scratch repo; a slow fetch cannot block a build.
VERIFY_DIR = "verify-scratch"   # under stack-land's state root; holds only the verifier's repo and its own lock
SYNC_VERIFY_FETCH_TIMEOUT = float(os.environ.get("LEDGER_SYNC_VERIFY_FETCH_TIMEOUT", "120"))   # seconds per git call
# Seconds ONE `ledger prs` run may spend on sync verification in total (#185): the per-call timeout bounds a call, this
# bounds the run, so N PRs times 120 s cannot add up to a hang. PRs past it are reported unverified.
SYNC_VERIFY_BUDGET = float(os.environ.get("LEDGER_SYNC_VERIFY_BUDGET", "600"))
BUDGET_SPENT = "budget spent"


class BudgetSpent(Exception):
    """The run-level verification budget ran out."""


def run_git(args, timeout):
    """git with a hard timeout and no credential prompt: stdout, RuntimeError(stderr) on a non-zero exit, and
    subprocess.TimeoutExpired (the child is killed) when it takes longer than `timeout`."""
    r = subprocess.run(["git", *args], capture_output=True, text=True, timeout=timeout,
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[:200])
    return r.stdout.strip()


class SyncVerifier:
    """True only for a commit stack-land.pure_sync_merge verifies, computed in a scratch repo that belongs to this
    verifier alone. Fails closed: when another verifier holds that repo (non-blocking lock), a git call times out or
    fails, nothing is verified and `why` says so."""

    def __init__(self, verified):
        self.verified, self.why, self.ready, self.lock, self.saved_scratch = verified, "", False, None, None
        self.repo, self.deadline = None, None

    def left(self):
        """Seconds of the run-level budget left (infinite before the first verification starts)."""
        return float("inf") if self.deadline is None else self.deadline - time.monotonic()

    def _lock(self, root):
        """True when this verifier owns `root`; sets `why` and returns False when it is busy or unusable."""
        try:
            root.mkdir(parents=True, exist_ok=True)
            self.lock = open(root / ".lock", "w")
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.why = "another ledger prs is verifying (verifier scratch lock held)"
        except OSError as e:
            self.why = f"verifier scratch unavailable: {e}"
        else:
            return True
        self.release()
        return False

    def _clone(self, sl, repo, t):
        """Clone into a temporary name and rename on success: a clone that times out or fails leaves no `repo/.git`
        behind to be mistaken for a finished one (the directory is this verifier's own, so removing it is fine)."""
        tmp = repo.with_name(repo.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)       # a leftover of an earlier killed run
        try:
            url = run_git(["-C", str(sl.MAIN_CHECKOUT), "remote", "get-url", "origin"], t)
            run_git(["clone", "-q", "--no-checkout", "--reference", str(sl.MAIN_CHECKOUT), url, str(tmp)], t)
            os.replace(tmp, repo)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

    def _sync(self, sl, repo, prs):
        if not (repo / ".git").exists():
            self._clone(sl, repo, self._call_timeout())
        run_git(["-C", str(repo), "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main"],
                self._call_timeout())
        refs = [f"+refs/pull/{n}/head:refs/stack-pr/{n}" for n in sorted(prs)]
        run_git(["-C", str(repo), "fetch", "-q", "origin", *refs], self._call_timeout())

    def _call_timeout(self):
        """The per-call timeout, cut to what is left of the run budget; BudgetSpent when nothing is left."""
        if self.left() <= 0:
            raise BudgetSpent(BUDGET_SPENT)
        return min(SYNC_VERIFY_FETCH_TIMEOUT, self.left())

    def prepare(self, prs):
        if self.ready or not prs:
            return
        sl = stack_land()
        root = Path(sl.STATE) / VERIFY_DIR
        if not self._lock(root):
            return
        self.saved_scratch, sl.SCRATCH, self.repo = getattr(sl, "SCRATCH", None), root / "repo", root / "repo"
        self.deadline = time.monotonic() + SYNC_VERIFY_BUDGET   # one deadline for _sync and every ok()
        try:
            self._sync(sl, root / "repo", prs)
            self.ready = True
        except BudgetSpent:
            self.why = BUDGET_SPENT
        except subprocess.TimeoutExpired as e:
            self.why = (BUDGET_SPENT if self.left() <= 0 else
                        f"sync unverified: a git clone/fetch timed out after {e.timeout:g}s")
        except (Exception, SystemExit) as e:
            self.why = f"scratch unavailable: {e}"

    def release(self):
        if self.saved_scratch is not None:
            stack_land().SCRATCH, self.saved_scratch = self.saved_scratch, None
        if self.lock:
            self.lock.close()
            self.lock = None

    def timed_out(self):
        """A check hung: later PRs fail fast (not ready) and the repo, possibly mid-merge, is dropped to be recloned."""
        self.ready = False
        self.why = f"sync unverified: a git check timed out after {SYNC_VERIFY_FETCH_TIMEOUT:g}s"
        shutil.rmtree(self.repo, ignore_errors=True)
        return False

    def ok(self, sha, parents) -> bool:
        if self.verified.get(sha) is True:
            return True
        if not self.ready:
            return False
        if self.left() <= 0:
            self.why = BUDGET_SPENT
            return False
        sl = stack_land()
        # bounds every git call of this one check, and never past the run budget
        sl.GIT_DEADLINE = time.monotonic() + min(SYNC_VERIFY_FETCH_TIMEOUT, self.left())
        try:
            good = bool(sl.pure_sync_merge(sha, parents))
        except subprocess.TimeoutExpired:
            good = self.timed_out()
            if self.left() <= 0:
                self.why = BUDGET_SPENT
        except (Exception, SystemExit):
            good = False
        finally:
            sl.GIT_DEADLINE = None
        if good:
            self.verified[sha] = True
        return good


def sync_after(commits, base, verify) -> bool:
    """True when `base` is in the PR's commit list and every commit after it is a github-actions[bot] merge that
    `verify(oid, parents)` accepts. A base outside the listed window, or any other commit, is False."""
    idx = next((i for i in range(len(commits) - 1, -1, -1)
                if base and (commits[i]["oid"].startswith(base) or base.startswith(commits[i]["oid"]))), None)
    if idx is None:
        return False
    return all(c["author"] == BOT and c["committer"] == BOT and len(c["parents"]) == 2
               and verify(c["oid"], c["parents"])
               for c in commits[idx + 1:])

def review_state(rv, p, verify) -> tuple:
    """(REVIEW_STATES member, sha, valid). approve = head is the reviewed one; +carried = a recorded carry covers the
    head; +sync = every commit after the approved sha is a verified bot main-sync; stale = the approve no longer covers
    the head; blocked/none as recorded."""
    verdict, sha, head = rv.get("review_verdict"), rv.get("review_sha") or "", p["head"]
    if not verdict or not sha:
        return "none", "", False
    if verdict != "approve":
        return "blocked", sha, False
    covers = covers_head(rv, head)
    if covers:
        return ("approve+carried" if covers == "carried" else "approve"), sha, True
    carried = rv.get("carried_sha") or ""
    if any(sync_after(p["commits"], b, verify) for b in (carried, sha) if b):
        return "approve+sync", sha, True
    return "stale", sha, False


# ---- ci: the latest STACK run holding this head --------------------------------------------------
def member_of(st, n):
    return next(((i, m) for i, m in enumerate(st["prs"]) if str(m.get("pr")) == str(n)), (None, None))


def pick_stack(stacks, p, verify):
    """(stack, index) for the latest stack holding this PR's current head (or a head it is a pure sync of), else
    ("stale", None) when stacks held the PR only at older heads, else (None, None)."""
    held = [(st, *member_of(st, p["number"])) for st in stacks]
    held = [(st, i, m) for st, i, m in held if m]
    for st, i, m in held:
        if m["head"] == p["head"]:
            return st, i
    if held and sync_after(p["commits"], held[0][2]["head"], verify):
        return held[0][0], held[0][1]
    return ("stale", None) if held else (None, None)


def ci_fields(st, i, p, runs) -> tuple:
    """(ci, stack id, failing jobs attributed to this PR)."""
    if st is None or st == "stale":
        return ("none" if st is None else "stale"), "-", []
    sid, bis = st["id"], st.get("bisect") or {}
    if i + 1 <= int(bis.get("green") or 0):
        return "green", sid, []
    run = runs.get(str(st.get("run_id")))
    if not st.get("run_id"):
        return unknown("no-run-recorded"), sid, []
    if not run or not run[0]:
        return unknown("run-unreadable"), sid, []
    status, concl, jobs = run
    if status != "completed":
        return "running", sid, []
    if concl == "success":
        return "green", sid, []
    if concl in RED:
        ejected = str(bis.get("ejected")) == str(p["number"])
        mine = [j for js in (bis.get("failing") or {}).values() for j in js] if ejected \
            else (jobs if len(st["prs"]) == 1 else [])
        return "red", sid, list(dict.fromkeys(re.sub(r"\s*\[[a-z_]+\]$", "", j) for j in mine))
    return "cancelled", sid, []


def merge_state(p) -> str:
    gen = tuple(stack_land().GENERATED_FILES)
    if conflicting(p):
        return "conflicting-gen-only" if p["files"] and all(f in gen for f in p["files"]) else "conflicting"
    return "mergeable" if mergeable(p) else unknown("mergeable-unknown")


def derive(review_valid, p, mergeable) -> list:
    """The blockers (BLOCKERS members, in bucket order) that keep this PR from `ready`."""
    why = {"review": not review_valid, "conflict": mergeable.startswith("conflicting"),
           "threads": threads_open(p["threads"]), "coderabbit": p.get("coderabbit") == "pending",
           "proofs": p["proofs"] != "ok", "draft": p["draft"],
           "unknown": mergeable.startswith("unknown") or p["proofs"].startswith("unknown")}
    return [b for b in BLOCKERS if why[b]]


def state_of(p, rv, owner, stacks, runs, verify, age) -> PRState:
    """THE accessor body: one PRState from the system-of-record facts. Nothing here is persisted."""
    review, sha, valid = review_state(rv, p, verify)
    stack, i = pick_stack(stacks, p, verify)
    ci, sid, jobs = ci_fields(stack, i, p, runs)
    mergeable = merge_state(p)
    why = derive(valid, p, mergeable)
    return PRState(pr=p["number"], head=p["head"][:9], ci=ci, ci_stack=sid, ci_jobs=jobs, review=review,
                   review_sha=sha[:9] or "-", mergeable=mergeable, threads=p["threads"], proofs=p["proofs"],
                   ready="no" if why else "yes", blockers=why, bucket=why[0] if why else "ready",
                   owner=owner or "-", batch=rv.get("batch") or "-", merger=rv.get("merger") or "-", age_s=age,
                   title=p["title"])


def candidates(prs, redis_get, stacks) -> set:
    """PRs that may need a pure-sync verification: an approve whose sha is not the head, or a newest-stack member whose
    recorded head moved. Over-approximating only costs one more ref in the single fetch."""
    out = set()
    for n, p in prs.items():
        rv = redis_get(n)
        covered = [x for x in (rv.get("review_sha"), rv.get("carried_sha")) if x]
        moved = any(m and m["head"] != p["head"] for m in [member_of(s, n)[1] for s in stacks[:1]])
        off = covered and not any(p["head"].startswith(x) for x in covered)
        if (rv.get("review_verdict") == "approve" and off) or moved:
            out.add(n)
    return out


def pr_states(repo, redis_get, owner_of, refresh=False) -> tuple:
    """THE accessor: ([PRState for every open PR], note). `ledger prs`, `--json` and any other reader go through here.
    redis_get(n) -> the ledger hash of PR n; owner_of(n) -> its owning session name."""
    prs, age, note = snapshot(repo, refresh)
    c = cache_load()
    stacks = stack_states()
    ids = sorted({s["run_id"] for s in stacks if s.get("run_id")})[-30:]
    runs = fetch_runs(repo, ids, c.get("runs") or {}) if ids and prs else {}
    verified = c.get("sync_ok") or {}
    ver = SyncVerifier(verified)
    try:
        ver.prepare(candidates(prs, redis_get, stacks))
        out = [state_of(p, redis_get(n), owner_of(n), stacks, runs, ver.ok, age) for n, p in prs.items()]
    finally:
        ver.release()
    if prs and (runs != c.get("runs") or verified != c.get("sync_ok")):
        cache_save({**cache_load(), "runs": runs, "sync_ok": verified})
    why = [x for x in (note and f"serving cache aged {age}s ({note})",
                       ver.why and f"sync not verified: {ver.why}") if x]
    return out, "; ".join(why)


# ---- output -----------------------------------------------------------------------------------------
def order(states) -> list:
    """Landing order: ready first, then by blocker kind (BUCKETS order), then PR number."""
    return sorted(states, key=lambda s: (BUCKETS.index(s.bucket), s.pr))


def text_cell(s, col) -> str:
    v = getattr(s, col)
    if col == "pr":
        return f"#{v}"
    if col == "ci" and s.ci_stack != "-" and not s.ci.startswith("unknown"):
        return f"{s.ci}@{s.ci_stack}"
    return f"{v}s" if col == "age_s" else str(v)


def render(states, plain=False) -> str:
    """Fixed columns in TEXT_COLUMNS order, one line per PR, a header row and a bucket-count footer (`plain` drops
    both).
    Cells never hold whitespace."""
    rows = [[text_cell(s, c) for c in TEXT_COLUMNS] for s in order(states)]
    head = [c.upper().replace("_S", "") for c in TEXT_COLUMNS]
    width = [max(len(x[i]) for x in [head] + rows) for i in range(len(head))]
    fmt = lambda r: " ".join(c.ljust(w) for c, w in zip(r, width)).rstrip()
    lines = [fmt(r) for r in rows]
    if plain:
        return "\n".join(lines)
    counts = " ".join(f"{b}={sum(1 for s in states if s.bucket == b)}" for b in BUCKETS)
    return "\n".join([fmt(head)] + lines + [f"# {len(states)} open PRs | buckets: {counts}"])


def legend() -> str:
    rows = [("ci", CI_STATES, "stack-land stack state + the stack run; <state>@<stack id>"),
            ("review", REVIEW_STATES, "ledger review log; +sync = only verified bot main-syncs after the approved sha"),
            ("mergeable", MERGE_STATES, "GitHub; conflicting-gen-only = conflict confined to GENERATED_FILES"),
            ("proofs", PROOF_STATES, "pr-coordinator proof-check"),
            ("ready", READY_STATES, "yes = review valid, threads 0, proofs ok, mergeable, not draft"),
            ("bucket", BUCKETS, "ready, else the first blocker kind in this order")]
    lines = [f"{k:<10} {' | '.join(v)}  -- {why}" for k, v, why in rows]
    return "\n".join(lines + ["any status  unknown:<reason>, reason one of " + ", ".join(REASONS),
                              "threads     unresolved review threads (100+ = first page full)",
                              "age         seconds since the GitHub snapshot was read (0 = fetched now)"])
