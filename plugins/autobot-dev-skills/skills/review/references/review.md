When to use: Run a PR review cycle — CI diagnosis, a three-angle finder pass, lint-only auto-fix, and the merge decision. Use when reviewing open PRs, working the review queue, or when a heartbeat tick has no assigned issue.

# Review Skill

Use this workflow when running a PR review cycle — either from a heartbeat or manually.

## Review output rules

- Findings first: a one-line verdict, then a table of severity / `file:line` / issue / fix.
- Review the three-dot diff (`base...head`), not a branch tip; quote evidence, never guess.
- A review is read-only (Bash limited to `git diff`, `grep`, `gh` views). Never approve as the repo owner; post verdicts as COMMENTED reviews only.

## Pre-Flight

1. List the open PRs: `gh pr list --state open --json number -q 'length'` — for scope, not for gating.
   - **There is no open-PR limit.** Dispatch gates on review capacity, not PR count. PRs
     accumulating means review is the bottleneck — do that, don't defer new work.
2. Check model availability and remaining usage. If low, switch to Haiku for status-only tasks.
3. Filter task queue: skip anything blocked on human action (OAuth, branch-protection admin). Log why each was skipped — do not retry.

## CI Diagnosis (Before Any Action)

For each PR, classify CI status as **passing**, **failing**, or **queued/running**:
```bash
gh pr checks <number> --json name,state,conclusion
```
- **Never cancel a run under a live ci-slot hold** (`ledger holds | grep ci-slot`), nor a `train-*` run while a trainmaster runs; queued checks are running normally
- Only act on checks in state `failure` or `error`
- Treat `code-quality` as a required blocking check

## Review Each PR (3-Angle Protocol)

For each PR with green or actionable CI:

1. Get exact file list: `gh pr diff $PR --name-only`
2. Dispatch 3 parallel finder agents with scoped prompts:
   - Security/auth/tenancy angle
   - Correctness/logic angle
   - Data-layer/edge-cases angle
3. Each agent: read only the listed files, return JSON `{file, line, severity, evidence}`
4. Verification pass: re-read each cited location, reject findings not grounded in real code

## Auto-Fix (Lint/Format Only)

For PRs blocked only on Black/isort/flake8/mypy:
1. Check out on a feature branch (if branch-protected, never push direct)
2. Fix the formatting by editing the files the CI check names (no local runs: see `lifecycle/references/session-lifecycle.md`)
3. Commit and push to the PR branch — never to a head the coordinator or a trainmaster already holds

## Merge Decision

Approved PRs go to the PR coordinator (`lifecycle/references/pr.md` Step 5). Hand off when:
- All required checks pass (not just code-quality)
- No blocking findings from the review pass
- Behind base is fine for CI (owner 2026-12-09: a sync from main needs no CI; the stack run is the gate
  for updating main). A green pre-flight carries across pure-sync merges; a conflict still needs resolving

Do NOT hand off when:
- CI checks are queued (wait for them)
- Blocking security or correctness findings exist
- CI is red — root-cause it; a tracking issue is not a substitute

- A green PR still reads `BLOCKED`: the ruleset's 1-approval rule targets external contributors and no session can self-approve. Read `rules/branches/<b>`, not classic `branches/<b>/protection` (it reports no review rule).
- `--admin` is only for the 1-approval rule, used by the merger, with all checks green and 0 unresolved
  threads. Never past red. Implementers never merge.

## PR Description Format

When creating or editing PR bodies, use these exact headings:
```
## Thinking Path
## What Changed
## Verification
## Model Used
```
Never use standard GitHub template sections (Summary, Test Plan, etc.).

## Checkpoint

After each PR cycle, write a brief status comment on the review's source issue:
- PRs reviewed: list with outcome
- PRs merged: list
- PRs still blocked: list with reason
- Next action: what the next heartbeat should do

This ensures the next heartbeat resumes cleanly instead of re-doing the same work.
