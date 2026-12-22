When to use: Create a pull request with pre-flight branch checks, targeting main by default

# /autobot-dev-skills:lifecycle pr - Create Pull Request

Target: `main` (the default branch; never `release`, the stable branch). There is no open-PR cap.

## Step 1 — Pre-Flight Checks

```bash
git branch --show-current          # must NOT be main or release
git status && git diff             # must be clean; if not, run /commit first
git log --oneline origin/main..HEAD
```

## Step 1.5 — Pre-Push Quality (MANDATORY)

No local runs: see `session-lifecycle.md` (No local test runs). Write to these, which CI checks:

- `print()` → `get_logger(__name__)` from `autobot_shared.logging_manager`; `console.*` → `createLogger()` from `@/utils/debugUtils`.
- Python formatting and import order follow the repo's black, isort and ruff configuration.

## Step 2 — Push Branch

```bash
git push -u origin <current-branch>
# Rejected? git pull --rebase origin main && git push
```

## Step 3 — Create PR

PR body must include these four headings: **Thinking Path · What Changed · Verification · Model Used**

Write the body to a file (never an inline `--body`: backticks in it execute as shell).

`Closes #N` auto-closes at merge: write it only when every AC is delivered, `Refs #N` otherwise. The merger posts the AC evidence; a failed AC reopens the issue.

```markdown
## Thinking Path
- <key decision>
## What Changed
- <change>
## Verification
- <command + output>
## Model Used
<model that did the work>

Refs #<issue-number>
```

```bash
~/.claude/scripts/pr-body create --base main --head <branch> \
  --title "<type>(scope): <description> (#issue-number)" <<'EOF'
<the body above>
EOF
```

`pr-body` (#82) is the one place a PR body is created or edited: the body comes on stdin, so no caller owns a shared
`body.md`; it is staged in a private per-PR, per-process file, and a body whose `Closes`/`Refs` line does not name the
PR's own issue (from `issue-<n>` in the branch, or `--issue`) is refused before publishing. To edit:
`pr-body get <pr>` prints the body and its `body-sha`; `pr-body edit <pr> --base-sha <sha>` publishes only if the body
is still the one you read.

## Step 4 — CI

- Never busy-poll: schedule one wakeup or arm one Monitor, then `gh pr checks <pr>` once when it fires.
- CI failing: root-cause, push a fix commit (not once a trainmaster has queued the head; see Step 5).

## Step 5 — Land and close

The PR coordinator owns every PR and lands it individually, merge commit, never squash: milestone first, then FIFO by submission. At most 2 PRs hold CI; a PR branch is synced with main before its CI run; Claude-edit PRs take the priority lane. Hand the coordinator the PR number + head SHA, then do not push to the head; further fixes go through the coordinator. Address it with `ledger addr <coordinator ledger name>` (`uds:<socket>`), never a display name: a display name needs a ref that changes on every restart (#301).

**While a trainmaster runs** (only then): the trainmaster batches approved PRs into a merge train and fixes small findings in-train. Never push to a head once it is queued in a train, and never cancel a `train-*` run.

The merger posts the per-AC evidence (Closes/Refs rule: Step 3).

```bash
gh issue comment <number> --body-file <file>   # per-AC evidence, after the merge
```

## Step 6: Worktree Cleanup (After Merge)

Once the PR is verified merged (`gh pr view <pr> --json state` = MERGED), clean up both local worktree and branch:

```bash
ledger release worktree <name>
git worktree remove .worktrees/<name>   # no force flag: a refusal is unfinished work
git branch -D <branch-name>
# remote branch normally deleted at landing; if not:
git push origin --delete <branch-name>
```

Do not leave merged worktrees on disk. Stale worktrees waste disk and confuse `git worktree list`.

## Red Flags (STOP)

- Branch is `main` or `release`
- Uncommitted changes present
- No issue reference in title or body
- Skipped pre-push quality checks (Step 1.5)
- Busy-polling CI, or pushing to a head the coordinator or a trainmaster already holds
