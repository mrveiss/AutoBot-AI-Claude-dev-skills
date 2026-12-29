# AutoBot-AI Claude Dev Skills

AutoBot-AI-specific [Claude Code](https://claude.com/claude-code) skills, packaged as a plugin
marketplace so every developer on the platform gets the **same** workflow setup with one install.

These encode the AutoBot-AI development workflow — the issue-to-merge loop, full-stack debugging,
and codebase auditing — and they hardcode AutoBot's conventions (`main` as the PR base, `release` as the stable branch, `autobot_shared`,
the deploy path, the required PR-body headings). They are the project-specific counterpart to the
general, reusable-anywhere skills in
[Claude-Dev-Skills](https://github.com/mrveiss/Claude-Dev-Skills).

> **Requires an [AutoBot-AI](https://github.com/mrveiss/AutoBot-AI) checkout.** These skills reference the platform's paths and conventions;
> they are not meant to run against an unrelated codebase.

Copyright © 2026 mrveiss · Apache-2.0.

---

## The one rule

Every skill here assumes it, so it is stated once rather than repeated in each.

**Say "I don't know" — never fabricate.**

A plausible-sounding guessed cause, count or verdict is the one error treated as
serious. Not because guessing is impolite, but because **for an agent a wrong
answer is not an opinion — it executes.** A person who fabricates a cause is
wrong until someone checks; an agent acts on it, at machine speed, against the
environment it needs to keep working. A guess produces an action, the action
produces new state, and the new state is then read as evidence.

**And an admission is not a closure — it is an opening.** *"I don't know"* means
*"I need help with this: let's research it, guide me, let's find the answer
together."* It is the rewarded move because it **starts** the conversation that
solves the problem, not because it ends one.

So the follow-through is not silence. In an interactive session, **ask right
then** — for the guidance, the decision, or the joint dig that closes the gap.
Where there is nobody to ask, leave the criterion unticked and say why, fix it in
scope or file it, and never drop it. An admission that opens no dialog and
produces no issue has lost the finding politely.

A *stated* gap is a finding. An *unstated* one is the defect. The same missing
knowledge produces either, depending only on whether someone wrote it down.

The operative form for anything mechanical: **distinguish *nothing found* from
*did not look*.** A check that never ran and a check that passed report the same
green, and only one of them means anything.

## Install

In Claude Code:

```
/plugin marketplace add mrveiss/AutoBot-AI-Claude-dev-skills
/plugin install autobot-dev-skills@autobot-ai-claude-dev-skills
```

or via the CLI:

```bash
claude plugin marketplace add mrveiss/AutoBot-AI-Claude-dev-skills
claude plugin install autobot-dev-skills@autobot-ai-claude-dev-skills
```

Every AutoBot developer runs the same two lines and gets the identical skill set — the point of
this repo. On a new machine, they restore the whole workflow.

## The skills

Five router skills. Each `SKILL.md` is a short decision table; the full workflow is read on demand from its `references/` folder.

- **`lifecycle`** (`autobot-dev-skills:lifecycle`) — the issue-to-merged-PR workflow. Covers the former `session-lifecycle`, `implement`, `batch-implement`, `drain`, `pr` and `github-cli` skills plus the absorbed AutoBot project skills `issue` (folded into `implement`), `commit`, `parallel`, `deploy` and `adopt` (`references/<old-name>.md`). Research (`research`, `research-to-issues`) lives in `/research-hub` in KarnakOS-private-skills.
- **`review`** (`autobot-dev-skills:review`) — PR review and validation. Covers `review`, `review-fleet` and `pre-merge-validate`, plus the read-only reviewer lenses `code-reviewer`, `code-skeptic` and `security-auditor`.
- **`audit`** (`autobot-dev-skills:audit`) — unwired-code and API-contract audits. Covers `api-wiring-audit`,
  `claims-audit` and `dead-code-audit` (which also holds the former AutoBot `dead-code-review`).
- **`debug`** (`autobot-dev-skills:debug`) — full-stack debugging across layers. Covers `debug-autobot`.
- **`engineering`** (`autobot-dev-skills:engineering`) — 20 domain lenses (backend, frontend, database, devops, performance, AI/ML, multimodal, testing, refactoring, architecture, planning, PRDs, design specs, documentation, content, sweeps, conversation compaction, memory capture and curation), one reference each. Invoke as `/autobot-dev-skills:engineering <lens>`.

## The agents

Seven model-pinned role agents in `plugins/autobot-dev-skills/agents/`, invoked as `autobot-dev-skills:<role>`. Each is a short router: hard constraints plus a table that loads the matching skill workflow.

| Agent | Model | Writes? | Routes to |
|---|---|---|---|
| `senior-developer` | sonnet | yes | `engineering` (build lenses), `lifecycle`, `debug`, `claude-dev-skills:coding` |
| `reviewer` | sonnet | no (read-only) | `review` lenses and PR review, `audit`, `claude-dev-skills:review-lenses` |
| `researcher` | fable | no (read-only; writes only `gh issue create` and the POST `sub_issues` / `dependencies/blocked_by` links) | `/research-hub technical`, `/research-hub to-issues` (KarnakOS-private-skills), `adopt` |
| `planner` | fable | yes (docs/plans, never code) | `engineering` (planning lenses) |
| `writer` | sonnet | yes | `engineering` (documentation-engineer, content-writer) |
| `sweeper` | haiku | no (read-only) | `engineering` (repo-sweeper) |
| `memory` | sonnet | yes | `engineering` (memory-monitor, memory-curator, conversation-compacter) |

## Configuration

The `debug` skill (`references/debug-autobot.md`) reads service hosts from environment variables — export them from your deployment
before use, never hardcode addresses:

```bash
export REDIS_HOST=… NPU_HOST=… BROWSER_HOST=… AISTACK_HOST=…
```

## Layout

```
.claude-plugin/marketplace.json            the marketplace manifest
plugins/autobot-dev-skills/
  .claude-plugin/plugin.json               the plugin manifest
  skills/<meta>/SKILL.md                    router (decision table)
  skills/<meta>/references/<workflow>.md   full workflow, read on demand
  agents/<role>.md                         model-pinned role agent (auto-discovered)
scripts/                                   the shared dev tools (ledger, pr-coordinator, ci-gate, ...) -- ONE copy
scripts/measure/                           re-runnable measurement tools
scripts/check-no-forks                     fails on a .bak* file or a second copy of a tool
```

Landing, CI and PR rules: [`docs/landing-rules.md`](docs/landing-rules.md), the one canonical rulebook
(linked from the help of `stack-land`, `ledger` and `pr-coordinator`).

The pre-checks execute a PR's own test code on the pre-check host. `stack-land --build` runs them only for the
stack's admitted members (`plan_prs`: open, mergeable, signed, ledger-approved at the current head); the standalone
`--precheck-targeted N..` runs the numbers the operator gives it, as before. Each checkout runs in a venv keyed on its
own requirement files (one backend venv, one SLM venv, as CI keeps two), built once per key under a per-key `flock`.
The standalone `--precheck-targeted` therefore pip-installs the PR's requirement files into a keyed venv on the host,
which is the same trust level as pytest running the PR's code there.

The python pre-checks (full, guards, targeted pytest groups) also start CI's service containers, the way CI's
`services:` do: the images, versions, env and health options are read from the `ci.yml` of the tree under test at run
time (never copied into `stack-land`), CI's own step that exports a service's host port runs as written, and the
containers are removed when the run ends. Only health options are passed through from the workflow, so a PR cannot
choose mounts or privileges. A host without a working container runtime answers `@@SETUP no-container-runtime`, a named
verdict that ejects nobody. `STACK_LAND_SERVICES_TIMEOUT` (default 240 s) bounds the start and the health wait. The
`run:` body of CI's port-export step **is executed on the pre-check host** (under the same timeout), so a PR that
changes that step runs its code there: the host is the trust boundary, as for the PR's own tests. A newline, carriage
return or NUL in any service name, image, env or option is refused (`@@SETUP service-definition-refused`); set
`STACK_LAND_SERVICES_REGISTRIES` (comma-separated registry hosts; Docker Hub images have none) to pin where images may
come from. Docker Hub images (no registry in the name) are matched by the literal entry `docker.io`. Unset, any
registry is accepted.

`stack-land --build` runs the targeted pre-check by default (opt out with `--no-precheck-targeted REASON`; the
contradictory pair with `--precheck-targeted` is refused). `SIDE_TEST_HOSTS` (whitespace-separated `user@host=keypath`
entries) spreads the members over several pre-check hosts; each host runs the same busy guard, and the run is refused
only when every host is busy or unreachable. Unset, the single `SIDE_TEST_*` host is the one entry.

`stack-land --precheck-only REF --paths TEST [TEST ...]` pre-checks a bare branch or sha (no PR) by running exactly the
named test files on the pre-check host, one pytest session per top-level root, with the same `@@FAIL`/`@@FBLK` markers
and the same red-log evidence retention as the targeted pre-check. Exit 0 is green; exit 3 is a failure (the failing
test ids are printed) or a setup failure: a path missing at the ref, or a root that collects zero tests, is never green.
Without `--paths` the pre-check is unchanged (repo_tests plus the api-wiring audit).

A bot (`github-actions[bot]`) main-sync merge is accepted as ours only when its tree equals the clean merge of its two
parents. The scratch repo first fetches any parent it lacks (and unshallows itself), so a missing object is never
read as a conflict. It is then reset, as for a build's merges, so a killed build's half-done checkout or merge cannot
fail the check (#359). A refusal names its cause. A non-2-parent merge, no parent on origin/main, a real conflict
(with its paths) or a tree that differs is a verdict: the PR is not ours. "No parent on origin/main" counts only
against origin/main as fetched in this planning pass: the scratch repo's own copy can predate the sync. A failure of
the scratch repo's own git operations (a parent it cannot read, the checkout, a merge with no conflict paths,
write-tree, that fetch) is no verdict. The PR then never counts as ours, never sets the stack's lane and waits for the
next build: `DEFERRED #N: ours lookup failed (...); retried next build`. Every commit's author is read first, and a
verdict on any of the PR's commits wins over a failure on another one, so a PR that is not ours rides a hosted stack
now instead of waiting. These recomputes, a build's merges and a land's regen sync hold the scratch repo's work lock
(`scratch-work.lock` beside it), so a `--plan`, which takes no stack lock, waits instead of resetting a build's or a
land's merge half-way.

A `--build` ended by SIGTERM or SIGHUP (`timeout`, a stopped background task, a closed session) exits 76 once its
cleanup has run: nothing was decided about the stack, so it is retried (#359). The cleanup gives the concurrency slot
back first. A stack already claimed whose ci.yml dispatch was not sent yet, or was refused, releases its claim and
retires its pushed branch. Only an HTTP 4xx answer is a refusal. From the dispatch POST on, GitHub may have created
the run before its answer is read, so a build that ends then, in the run-id poll too, keeps the claim and the branch,
and a POST that fails any other way (a 5xx, a lost answer, a killed `gh`) exits 76 the same way. The 76 names that
stack, and its claim holds the slot until it lapses (`STACK_LAND_CLAIM_TTL_S`), as the claim of a run whose id could
not be read does. A build whose run id is already in its state file exits 0 with its `pushed and dispatched; run N`
line: only superseding older stacks and the `stack-ci` statuses may not have run.
The child process of the step it was in (git, gh) gets SIGTERM, then SIGKILL after `PR_COORDINATOR_KILL_DRAIN`
seconds (default 5), so git removes its lock files. A regen recipe it waits on is killed with its process group.
Every later signal is ignored until the cleanup ends, and a SIGHUP already ignored when the build starts (`nohup`)
stays ignored. A signal whose handler ran inside a finalizer or `sys.unraisablehook`, where Python discards the
exception it raises, is sent again once the build is out of that hook (`STACK_LAND_REDELIVER_AFTER_S`, default 0.05 s).
SIGKILL cannot be handled: the slot reservation stays
until its TTL lapses, `STACK_LAND_CLAIM_TTL_S` (default 3600 s), or during a pre-check step that TTL plus the step's
budget (twice `STACK_LAND_PRECHECK_TIMEOUT` plus the SSH slack: 9180 s by default). `landing-loop` therefore ends a
timed-out run with SIGTERM and sends SIGKILL only after `LANDING_LOOP_KILL_GRACE` seconds (default 10).

**Pre-check account install step (#281).** The pre-check starts the `services:` containers of the checkout's `ci.yml`,
so the account that runs `stack-land` on the pre-check host must pass `docker info`. Add it to the container runtime's
group, then restart `landing-loop` from a new login: a running loop keeps the groups it started with. Without this every
build stops with `PRECHECK FAILED (sidepiece setup): no-container-runtime`.

## Installing the shared scripts

`scripts/` is the only copy of the shared dev tools. The Claude Code config's scripts directory is
an install of it, never edited in place: it is a symlink to this clone's `scripts/`.

```bash
# once per machine; the clone can live anywhere
CLONE=/path/to/AutoBot-AI-Claude-dev-skills
[ -e ~/.claude/scripts ] && [ ! -L ~/.claude/scripts ] && mv ~/.claude/scripts ~/.claude/scripts.pre-install  # keep, then check-no-forks flags it
ln -s "$CLONE/scripts" ~/.claude/scripts
```

Do the swap when no session is running a tool from that directory (the ledger and the PR coordinator
run from it). Edit a tool in a worktree of this repo and open a PR; never in `~/.claude/scripts`
(that edits the clone's checkout in place) and never leave a `.bak-*` copy -- git is the history.

Tools read their paths from the environment: `$HOME`, the git top level, or an override
(`AUTOBOT_REPO`, `CLAUDE_CONFIG_DIR`).

`scripts/check-no-forks` fails if a `*.bak*` file, or a second file sharing a `scripts/` tool's
name, exists under `~/.claude/scripts` or `~/.claude/state` (not `state/4e-artifacts-*`,
`state/drift-removed-*`, `*/tree/*`). `check-no-forks --repo-only` checks the repo's own
`scripts/` for duplicate names and needs no install; run it before every PR that touches `scripts/`
(this repo has no CI workflow yet to run it).

## side-test

`scripts/side-test` runs targeted tests of an owner branch on a test host. Its target (`SIDE_TEST_HOST`,
`SIDE_TEST_USER`, `SIDE_TEST_KEY`, and every other `SIDE_TEST_*` variable) comes from the environment or, when the
environment has none, from one `NAME=value` config file outside the repo (`$SIDE_TEST_CONFIG`, else
`$CLAUDE_CONFIG_DIR/side-test.env`, else `~/.claude/side-test.env`). Its venv installs what CI installs for the
backend suite (`requirements-ci.txt`, `requirements-ci-test.txt`). The uploaded tree is the provenance-checked sha's
tree and is given a minimal git history on the host (a base commit at `origin/main`, a head commit), so tests that
call `git ls-files` or `git merge-base HEAD origin/main` run; the host refuses to run anything if HEAD's tree id is
not the checked sha's.

## The landing loop and the ledger tunnel

Installed with the rest of `scripts/` (the symlink above). Nothing about a host or an account is in the repo; everything
comes from the environment, usually a systemd `EnvironmentFile`.

- `scripts/landing-loop` drives `stack-land` on the CI host: each tick lands every green stack, partial-lands every red
  one, then fills free slots and builds the ordered Dependabot PRs. `landing-loop --once` runs one pass. It decides from
  stack-land's **exit code**, never from refusal text: `0` landed, `75` satellite pending, `77` satellite without a verdict (cancelled and the like: re-run that workflow; still unfinished after `STACK_LAND_SATELLITE_MAX_AGE_S`, default 3600: cancel and re-run it) and `76` infrastructure
  unavailable (ledger, GitHub, the stack lock or every concurrency slot) are retried and never write the stack's done
  marker, any other non-zero is a verdict and does. Variables: `STACK_LAND_STATE`, `LANDING_LOOP_CHECKOUT`,
  `LANDING_LOOP_REPO`, `LANDING_LOOP_STACK_LAND`, `LANDING_LOOP_RETIRE`, `LANDING_LOOP_LOG`, `LANDING_LOOP_BUILD_LOGS`,
  `LANDING_LOOP_SINCE`, `LANDING_LOOP_EXCLUDE_RE`, `LANDING_LOOP_DEP_ORDER`, `LANDING_LOOP_INFLIGHT_MAX`,
  `LANDING_LOOP_SLEEP`, `LANDING_LOOP_RETIRE_TRIES`, `LANDING_LOOP_RETIRE_WAIT`, `LANDING_LOOP_INFRA_CAP`,
  `LANDING_LOOP_LAND_TIMEOUT`, `LANDING_LOOP_GH_TIMEOUT` (defaults in the script header). `STACK_LAND_STATE` and
  `LANDING_LOOP_REPO` are required: no state path or repository is built in. After `LANDING_LOOP_INFRA_CAP` consecutive
  76s or 77s a stack emits an `escalate` event and stops holding a fill slot. That frees only the loop's fill count: a
  green held stack still takes one of stack-land's `STACK_LAND_MAX_CONCURRENT` slots, so builds are refused at that cap
  until you re-run or retire it (#357). A build's pre-check runs in a background
  thread while the loop keeps ticking every `LANDING_LOOP_SLEEP` s, so a finished run lands within one poll (#289). `scripts/systemd/landing-loop.service` runs
  it: a config error exits 2 and is not restarted, and
  `TimeoutStopSec=900` lets an in-flight land finish on a stop (raise it with the land timeout).
- `scripts/stack-retire ID REASON` retires one stack under the stack lock (the loop calls it when main moved under a
  green stack). Exit 0 retired, 1 not (lock held).
- `scripts/ledger-tunnel` forwards the coordinator host's ledger socket to the CI host so both share ONE ledger, and
  `scripts/systemd/ledger-tunnel@.service` runs it as a `systemd --user` unit (`Restart=always`, started at login with
  `loginctl enable-linger`). Variables: `LEDGER_TUNNEL_TARGET` (`user@host`), `LEDGER_TUNNEL_KEY`,
  `LEDGER_TUNNEL_SOCKET` (required, absolute, the same path on both ends; the far socket is removed only when
  nothing listens on it). The install steps are the unit file's header.

## Updating

```bash
claude plugin marketplace update autobot-ai-claude-dev-skills
```

## Relationship to the AutoBot-AI repo

The general half of this discipline lives in
[Claude-Dev-Skills](https://github.com/mrveiss/Claude-Dev-Skills) — reusable on any project. This
repo holds the half that only makes sense with AutoBot-AI. Keeping them apart means a general
skill improves for everyone while a project-specific one stays where its conventions apply.
