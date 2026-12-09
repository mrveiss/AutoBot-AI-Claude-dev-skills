# PR state: the canonical record

`scripts/pr_state.py` defines the ONE per-PR state record (`PRState`) and its accessor `pr_states()`. `ledger prs` and
`ledger prs --json` read through it. `ledger prs --legend` prints the legend below from the same constants.

## System of record per field

Everything else is a projection recomputed on every read; derived state is never persisted as truth. The only cache is
a TTL copy of the GitHub snapshot (`LEDGER_PRS_TTL`, default 120 s) and immutable facts (completed runs, verified sync
commits); every row shows the snapshot age.

| Field | Source of record |
|---|---|
| head, mergeable, threads, draft | GitHub, one GraphQL query for all open PRs |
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
| bucket | ready, review, conflict, threads, proofs, draft, unknown |
| unknown reasons | snapshot-unavailable, proof-check-failed, mergeable-unknown, run-unreadable, no-run-recorded |

`ready` = review is approve/+carried/+sync, threads 0, proofs ok, mergeable, not draft. `bucket` is `ready` or the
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
