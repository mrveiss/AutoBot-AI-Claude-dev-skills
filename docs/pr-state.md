# PR state: the canonical record

`scripts/pr_state.py` defines the ONE per-PR state record (`PRState`) and its accessor `pr_states()`. `ledger prs` and
`ledger prs --json` read through it. `ledger prs --legend` prints the legend below from the same constants.

## System of record per field

Everything else is a projection recomputed on every read; derived state is never persisted as truth. The only cache is
a TTL copy of the GitHub snapshot (`LEDGER_PRS_TTL`, default 120 s) and immutable facts (completed runs, verified sync
commits); every row shows the snapshot age.

| Field | Source of record |
|---|---|
| head, mergeable, threads, draft, coderabbit | GitHub, one GraphQL query for all open PRs |
| review | ledger review log (`lg:pr:<n>` review_* / carried_*); `+sync` verified by `stack-land` `pure_sync_merge` |
| ci | stack-land stack state files (`stacks/<id>.json`) and the stack run they name |
| proofs | `pr-coordinator` `proof_status` |
| owner, batch, merger | ledger |
| ready, blockers, bucket | derived |

## Enumerated values (no free text; unknown is `unknown:<reason>`, never blank)

| Column | Values |
|---|---|
| ci | none, running, green, red, stale, cancelled (text `<state>@<stack>`); stale = head moved, not a pure sync |
| review | approve, approve+carried, approve+sync, stale, blocked, none |
| mergeable | mergeable, conflicting, conflicting-gen-only |
| proofs | ok, missing, unsigned |
| ready | yes, no |
| bucket | ready, review, conflict, threads, coderabbit, proofs, draft, unknown |
| unknown reasons | snapshot-unavailable, proof-check-failed, mergeable-unknown, run-unreadable, no-run-recorded |

`ready` = review is approve/+carried/+sync, threads 0, CodeRabbit's review of the head landed, proofs ok, mergeable,
not draft. `bucket` is `ready` or the
first blocker kind in the order above. Rows are sorted ready first, then by bucket, then PR number.
`--json` emits one `PRState` object per PR (adds `ci_jobs`, `blockers`, `review_sha`, `age_s`, `title`) and validates
against `pr_state.validate`.

## Columns of the text table

`PR HEAD CI REVIEW MERGEABLE THREADS PROOFS READY BUCKET OWNER BATCH MERGER AGE`, one line per PR, no cell holds
whitespace, a header row first and a `# <n> open PRs | buckets: ...` footer last (`--plain` drops both).
Filters: `--bucket`, `--owner`, `--batch`, `--attention`. `--refresh` bypasses the TTL.

## Env

`LEDGER_PRS_TTL` (120), `LEDGER_PRS_CACHE`, `LEDGER_PRS_MIN_RATE` (300 graphql points left), `LEDGER_PRS_PAGE` (25),
`LEDGER_PRS_RUN_LOOKUPS` (10).

## Proofs: the Reviewer verdict

`pr-coordinator` `reviewer_verdict` maps the Reviewer cell to a closed set: holds, out-of-scope, pending, fails.
`proofs=ok` needs every row holds or out-of-scope. out-of-scope (an AC the PR honestly does not meet) needs the
follow-up issue (`#N`) in the Argument cell; the legacy "holds at <sha> as OUT OF SCOPE" is read as out-of-scope and
needs no naming. A literal `|` in a cell is written `\|`; an unescaped one is reported as such, not as a cell count.

## CodeRabbit's review of the head (#179)

CodeRabbit re-reviews every push and its threads arrive minutes after the commit, so an unresolved-thread count read
before that review is not a verdict. The `coderabbit` blocker holds a PR out of `ready` while that review of the CURRENT
head has not landed. It has landed (`pr_state.reviewer_state`) when a CodeRabbit review names the head commit, or its
CodeRabbit check run has finished: a completed check run is authoritative whatever its conclusion (a rate-limited review
concludes there too), and no comment text is matched. A running check, a head with no signal yet that is younger than
`LEDGER_CR_START_GRACE_S` (900 s), and a rollup page truncated without the CodeRabbit check are all pending, but never
past `LEDGER_CR_PENDING_MAX_S` (3600 s) of head age, so a check stuck QUEUED or IN_PROGRESS cannot hold a PR forever.
Both clocks run from the head commit's `committedDate`, which can predate the push. The thread count is read after that,
so a thread created after the signature turns the PR back to the `threads` bucket. The poller also writes a
`pr.threads` event (naming the signer) the poll after a thread opens on an approved head.

## READY is CI-ready, not CI-green

CI runs only on the landing stack (owner 2026-12-09), so a signed PR waiting to land has no CI yet and `ready` never
requires a green run. `ledger ready` lists the `ready` PRs whose stack run at the head is not red; a red run still holds
a PR back. When the snapshot cannot be read it prints the reason and exits 1: an unreadable snapshot is not "nothing
ready".

## One definition per fact (#162)

`pr_state.py` owns the pure definitions the ledger and `pr-coordinator` both use: `covers_head` (which recorded review
sha covers a head), `approved_sha`, `conflicting`, `mergeable`, `mergeability_unknown`, `threads_open`, `recorded_ci`,
`review_gate` (the pure half of `review_ok`: approved / carry / no). `review_ok` in `pr-coordinator` is `review_gate`
plus the gh-backed carry check and the `ledger carry` write; `stack-land` admission reads `mergeable` from
`pr_state`. `ledger ready` reads `ready` from `pr_states`; neither script keeps its own copy.
