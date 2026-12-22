# Landing rulebook

The ONE canonical rulebook for queueing, CI, stacks and landing PRs. Read top to bottom; cite rules by ID (L5.2).
A rule is one imperative row. Where two dated rules disagreed, the newest dated owner rule won; a conflict still
undecided is listed under "Open conflicts" (currently none). Rules replaced by newer ones are listed under
"Superseded" and must not be followed. Add or change a rule here only, with a date in the commit message.

Scope: the main product repo's PRs. The dev-skills repo follows L6.8.

## Enforced-by key

| Code | Meaning |
|---|---|
| SL | `stack-land` (`--plan`, `--build`, `--status`, `--split`, `--land`) |
| PC | `pr-coordinator` (one tick; `--proof-check`, `--findings-gate`, `--dispatch`) |
| LG | `ledger` (claims, holds, review, carry, set, prs) |
| CC | `ci-cancel` (the one way to cancel a run) |
| WF | a GitHub workflow or required check in the product repo |
| HK | a pre-commit hook |
| M | manual: nothing checks it, so a session must |



## 1 Queue and order

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L1.1 | Land in the numbered landing order; never merge a later PR first. | Reordering re-syncs the rest | PC, SL |
| L1.2 | Order by arrival (ascending PR number); milestone orders nothing. | Old PRs stayed unlanded | PC |
| L1.3 | Put main-blocker and inherited-breakage fixes ahead of all lanes. | A bad base reds all PRs | PC unblocker |
| L1.4 | Put M4 PRs after CI PRs, ahead of the rest; arrival order inside. (C1, 12-09) | M4 speeds later PRs | PC, M |
| L1.5 | Put CI-process PRs first of all, then M4, then arrival. (C1, 12-09) | A broken pipeline taxes all | PC, M |
| L1.6 | Order Claude-instruction-file PRs as any PR; no lane. (C1, 12-09) | Old 11-26 lane superseded | PC |
| L1.7 | Count a live foreign slot hold as ahead; skip a stale one. | A dead session must not jam | PC |
| L1.8 | Park a release promotion last: no slot, no CI dispatch. | main already proved it | PC |
| L1.9 | Keep a draft, conflicting or red PR's place, but out of the stack. | Its place is earned | SL, PC |
| L1.10 | Keep one stack always running and on course; build the next at once. | Else nothing lands | M |
| L1.11 | At 25+ open PRs open no PR, even for a main-blocker; ride the owner PR. (C3, 12-09) | Backlog | WF, M |
| L1.12 | Ride security and owner-approved work on a same-component open PR. | Throttle | M |
| L1.13 | Ask the coordinator for the host PR; push only a branch until named. | One owner of the chain | M |
| L1.14 | Keep a PR at 100 files or fewer. | One reviewable landing unit | M |
| L1.15 | Fold open PRs sharing a hand-written file into the earliest one. | No conflict rounds | M |
| L1.16 | Exempt generated and shared-record files from the fold (L1.15). | They regenerate | M |
| L1.17 | Give each PR its passengers at creation; never repack into trains. | A train is a bigger PR | M |
| L1.18 | Share one PR for frontend and backend only for the same problem. | Fast frontend CI | M |
| L1.19 | Batch unrelated frontend-only fixes only if no backend file changes. | Cheap CI scope | M |
| L1.20 | Label each PR with its issue's milestone and phase at creation. | Findable by milestone | M |
| L1.21 | Board a docs-only PR on a stack with code PRs. (C9, 12-09) | Docs never ride alone | SL, M |
| L1.22 | Open a PR only for work meant to merge; no probe PRs. | Closed-unmerged is waste | M |
| L1.24 | Ride passengers on any open same-component PR; land-next only orders. (C10, 12-09) | Not a host test | M |
| L1.23 | Append to an open PR of the same scope before opening a new one. | One CI per batch | M |

## 2 Before CI (ready = L2.2 to L2.8)

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L2.1 | Call a PR READY only when L2.2 to L2.8 hold at its current head. | One definition | LG ready |
| L2.2 | Put a valid Requirement proofs table in the PR body. | Proof before CI | PC --proof-check |
| L2.3 | Get an independent reviewer pass on the head: NO-REGRESSION verdict. | A sign = someone read it | LG review |
| L2.4 | Have a fix round's logic delta reviewed independently; never self-sign. | Spot-check missed a break | M |
| L2.5 | Answer every review thread (fix, or reasoned reply) before stacking. | Open threads block merge | PC report |
| L2.6 | Fix a valid finding in the PR, canonically; file only for decisions. | No second copy | M |
| L2.7 | Merge main once, regenerate generated files, then push ONCE. | One push per cycle | M |
| L2.8 | Fill the required PR-body headings and issue links. | Metadata gate | WF |
| L2.9 | Regenerate api.ts with the gate's recipe; never hand-edit or merge it. | A hand merge broke 6 jobs | WF |
| L2.10 | List every open issue and PR on a file before editing; fix all in one pass. | One pass per file | M |
| L2.11 | Fix a defect where first seen, in that PR; filing alone is unfinished. | Backlog grew by filing | M |
| L2.12 | Fix a defect class once in one home; list its instances there. | One defect, one fix | M |
| L2.13 | Fix an inherited base failure once, on the PR closest to green. | Others just sync main | M |
| L2.14 | Fix a stale test as a passenger on the closest open PR. | False confidence | M |
| L2.15 | Clear a warning by meeting the check; never silence; never block merge. | Posture, not speed | M |
| L2.16 | Add no passenger to a PR in a running stack; one voids approval. | Restarts the run | M |
| L2.17 | Push nothing to a PR while its stack run is in flight, unless red. | Each push wastes the run | M |
| L2.18 | Write Refs #N for an issue with ACs; close it later with AC evidence. | Auto-close left ACs unmet | M |
| L2.19 | Run no test or guard on the workstation; CI gates (targeted: L8.8). (C6, 12-09) | Duplicates CI | M |
| L2.20 | Push with --no-verify only as its own command, never after a commit. | Hook blocks chained form | HK |
| L2.21 | Tell the owning session before fixing in its PR, and with the new head. | No colliding pushes | M |

## 3 Stack build

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L3.1 | Admit only: open, ready, mergeable, no hold, approve at head (L6.5), no ci-red. | Landable only | SL --plan |
| L3.2 | Stack at most 8 PRs per run, in landing order. | Owner raised 4 to 8 | SL --max |
| L3.3 | Build as no-ff merges on current main on branch stack/ID. | Tests PR plus main | SL --build |
| L3.4 | Admit a signed, conflict-free PR without any pre-flight result. | No per-PR CI | SL |
| L3.5 | Admit a PR behind main; sync only at stack build. (C8, 12-09) | Stack tests merge | SL --build |
| L3.6 | Carry an approve over a clean main merge or empty start-CI commit. | Syncs add no code | LG carry, PC |
| L3.7 | Trust a bot head only if it is a pure sync merge. | Else unreviewed code | SL stack_ours |
| L3.8 | Treat a stack containing any external PR as untrusted (hosted). | Fork code never self-hosted | SL |
| L3.8a | Skip a fork-head PR at candidate selection (`plan_prs`) unless the ledger `lg:pr:<n>` `fork_approved` equals its CURRENT head sha (a human records it; neither tool writes it): the skip prints `fork-head #N skipped: needs mirror procedure (#295)`, never sets the lane, is never packed. An approved fork head is a normal candidate, but `stack_ours_why` makes it not-ours, so its stack is hosted (L3.8). `dispatch_metadata` dispatches its metadata workflows at the `ci/pr-<n>` mirror that pr-coordinator's `mirror_fork_head` pushes at the same sha (refused without the approval), and `end_stack` deletes the mirror via `mirror_cleanup`; a moved head loses the approval (pinned to the sha) and is skipped again (#299). | A fork PR must not starve the queue or abort a build, and approved fork code runs only hosted | SL plan_prs, dispatch_metadata, end_stack |
| L3.9 | Dispatch each member's metadata workflows and keep land-next on it. | Merge gates need them | SL --build |
| L3.10 | Start no stack on a flooded runner queue; tiers 1 and 2 go first. | Landing run starved | PC |
| L3.11 | Record our own approval of an external PR; the coordinator never does. | We own the repo | LG set |
| L3.12 | Give an ownerless PR to the coordinator, which fixes its reds. | No PR waits on unknown | LG, PC |

## 4 CI (where and what runs)

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L4.1 | Run CI only on the stack landing on main; no pre-flight, none elsewhere. | Capacity goes to landing | SL, WF |
| L4.2 | Run no CI on a main-to-branch sync or on a push to main. | The stack proved that tree | WF |
| L4.3 | Scope tests by component: a PR runs the trees it touches; shared runs all. | Cheaper CI | WF |
| L4.4 | Start no CI on a conflicting PR; short-check fails fast. | Impossible merge | WF |
| L4.5 | Dispatch from the PR or stack branch ref, never --ref main. | Else it self-cancels | PC, WF |
| L4.6 | Cancel a run only via ci-cancel; it refuses main, release, push runs. | Attributable cancels | CC |
| L4.7 | Leave coordinator-owned dispatches to it, even when stalled; report the stall. | One sequencer | M |
| L4.8 | Route compute: 1 landing run, 2 next to land, 3 rest; pace dispatches. | Routing, not a CI cap | PC |
| L4.9 | Never cap CI width; cap the PR count instead. | Limit PRs, not CI | M |
| L4.10 | Key caches by version source only (lockfile, pin, hash); no run id or date. | Bump-only invalidation | WF |
| L4.11 | Root-cause a CI-process failure before the queue; never work around it. | It taxes every PR | M |
| L4.12 | Fix all CI faults in one push on the PR owning ci.yml. | Piecemeal cost a stack each | M |
| L4.13 | Remove an overkill job only for a proven equivalent, named in the PR. | Never delete code | M |
| L4.14 | Cancel every pull_request-event run once CI is dispatch-only; pace unparks. | Old branches flood CI | PC |
| L4.15 | Add ci:full to a dependabot PR before any dispatch. | ci.yml holds its suite otherwise | PC |
| L4.16 | Force-cancel a refused cancel once; refused both ways = UNCANCELLABLE, no retry. | No retry loop | CC |
| L4.17 | Every build records its live stack in the ledger (`lg:stack:<id>`, `ledger stacks`); each builder admits a build against the UNION of all builders: slot cap, PR and file overlap. Ledger unreachable = INFRA_RC 76, never a blind build (#323). | Two builders, one repo, one slot cap | SL, LG |

## 5 Red stack

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L5.1 | Let a red stack finish; never cancel siblings. (C7, 12-09) | Early cancel hid failures | WF, M |
| L5.2 | Read every failed job and the guard results before fixing anything. | One fix per cycle is slow | SL --status |
| L5.3 | Fix all failures of a member in ONE push. | Each cycle costs a full run | M |
| L5.4 | Eject the culprit (ci-red plus record); restack the rest at once. | One red must not stop all | SL --split |
| L5.5 | Bisect a red stack with --split; land the green prefix. | Partial progress | SL --split |
| L5.6 | Re-run an infra-only failure once; a second failure is real. | Runner flakes | PC |
| L5.7 | On a known-flake match, fix the root cause in the same turn. | Sightings raise priority | M |
| L5.8 | Treat a failure on 2+ PRs as one shared cause: one fix, front of queue. | Fix once | M |
| L5.9 | Confirm red from the check-runs API before acting. | Ledger red can be stale | M |
| L5.10 | Move reviewed main-fix commits to the open PR owning the file, not a new PR at 25+. | Main stays red | M |
| L5.11 | Treat GitHub 5xx and container-network faults as infra; a red mark lapses. | Stale marks parked PRs | PC |

## 6 Landing

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L6.1 | Land only after a green stack run, findings gate, proof-check, live re-verify. | Gates go stale | SL --land |
| L6.2 | Merge each PR separately, in order, with --match-head-commit. | History per PR | SL --land |
| L6.3 | Use --admin only for the external-review rule; never past CI. (C2, 12-09) | Owners approve | SL, SM |
| L6.4 | Assert main's tree equals the stack's tree after the merges. | Proves what was tested | SL --land |
| L6.5 | Board an own PR only with approve at head or pure syncs. (C5, 12-09) | Sign = read head | LG carry, SL |
| L6.6 | Treat each PR (100 files or fewer) as its own landing unit; no trains. | Trains couple failures | SL |
| L6.7 | Land a CI PR via a green stack run, solo if urgent; force = priority. (C2, 12-09) | No skipped gates | SL, M |
| L6.8 | Merge a dev-skills PR once hooks pass (--admin, match head, base release). | Hooks run the suite | HK |
| L6.9 | Fast-forward the installed dev-skills checkout after its merge. | Tools run new code | M |
| L6.10 | Release only a tree a green stack run verified. (C4, 12-09) | Main runs no CI | PC, WF |
| L6.11 | Sync main to release only at a release-eligible tip (L6.10); owner merges. | Sync takes the tip | M |
| L6.12 | Review a member whose head missed the landed stack; never close it. | Extra commits are work | M |

## 7 After landing

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L7.1 | Remove land-next from landed PRs and from any a refused land left. | Stale slot label | SL |
| L7.2 | Close the issue at the merge, with per-AC code evidence from base. | Merging does not close | M |
| L7.3 | Report each landing and each red to the owning session. | Owners stay informed | PC attention |
| L7.4 | Check main after a merge changing a counted population; re-pin on a PR. | Reach-floor fails on main | M |
| L7.5 | Run a real Release run after a release.yml change; trace later steps first. | PR CI never runs it | M |
| L7.6 | Never auto-sync a land-next PR to be current. (C8, 12-09) | Sync lost green runs | WF |
| L7.7 | Take a landed fix by syncing main; never re-fix it per PR. | Fix once | M |
| L7.8 | Delete a branch or worktree only after its content is verified in base. | Debris is unfinished work | M |
| L7.9 | Run the post-merge duties recorded for a PR when it lands. | Handover would be lost | M |

## 8 Runners and sidepiece

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L8.1 | Send every ci.yml job of a trusted run to self-hosted via heavy_runner. | Hosted queues stall | WF |
| L8.2 | Define trusted as code we authored; forks, externals, unknown stay hosted. | Fail closed | WF, SL |
| L8.3 | Never route untrusted code to the runner host or run external code there. | Root-equivalent host | WF |
| L8.4 | Give every new CI job the same runs-on expression. | No hosted-only jobs | WF |
| L8.5 | Flip the HEAVY_RUNNER switch only with the owner's say-so. | Capacity vs stability | M |
| L8.6 | Keep a persistent on-disk cache for every downloader on self-hosted. | Downloads dominate setup | WF |
| L8.7 | Spend the hosted 10 GB cache on content-keyed entries only. | Eviction re-downloads | WF |
| L8.8 | Run targeted tests on the runner host only. (C6, 12-09; OWNER_RULES row 32 follows) | Shared host | M |
| L8.9 | Run them only in an existing venv; never pip install, clone, bundle there. | Load took the host down | M |
| L8.10 | CI wins by nice, not refusal; pre-check guard is hardware-only. Clean scratch. (12-20) | Shared capacity | M |
| L8.11 | Keep runner /tmp on disk; install there any dependency hosted images carry. | OOM and false reds | M |
| L8.12 | `--build` pre-checks by default; opt out with `--no-precheck-targeted "reason"`. (12-20) | 45m red | M |
| L8.13 | Pre-check account passes `docker info`: join runtime group, restart `landing-loop`. (#281) | No runtime | M |

## 9 Coordination and ownership

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L9.1 | Let one coordinator own landing; sessions submit and fix their own reds. | One chain | PC |
| L9.2 | Record every PR's owner with ledger set N --owner. | Reds reach someone | LG |
| L9.3 | Claim every worktree, branch and PR in the ledger; release when pushed. | One ownership answer | LG claim |
| L9.4 | Touch another session's branch, PR or worktree only if abandoned and claimed. | No collisions | LG who |
| L9.5 | Read PR state through one schema and accessor; closed enums, never blank. | One system of record | LG, SL, PC |
| L9.6 | Keep GitHub the system of record; the ledger is a rebuildable projection. | No drift | LG |
| L9.7 | Write names, not ids; put no session ids or roles in tickets or PRs. | Readable, no leaks | M |
| L9.8 | Link a rule to its row here; never restate it in a brief. | One home | M |
| L9.9 | Park dependabot PRs without an owner; report only. | No fixer for bots | PC |
| L9.10 | Check open sibling PRs on your files (gh pr list --json files) first. | Fold, do not collide | M |
| L9.11 | Refuse a lapsed worktree claim while its owner lives and the directory exists. | A TTL must not steal | LG |
| L9.12 | Brief an agent for one issue or PR per run; a follow-up is a fresh run (lifecycle `parallel.md`, #75). | 1.6M-token runs | M |

## 10 Safety (never)

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L10.1 | Never merge red CI, and never --admin past it. | A red head cannot land | SL, WF |
| L10.2 | Never use git commit --no-verify or bypass hooks via core.hooksPath. | Hooks are the gate | HK |
| L10.3 | Never push to a protected branch; use a feature branch and a PR. | Protected | WF |
| L10.4 | Never loosen a guard, ratchet, baseline, pin or ceiling to get green. | Quality over speed | M |
| L10.5 | Never git stash; commit to a branch and place leftovers in a PR. | Stashes hide work | M |
| L10.6 | Never add commit trailers. | Sole-author rule | WF |
| L10.7 | Never put IPs, hosts, secrets or internal paths in issues, PRs, comments. | Public repo | M |
| L10.8 | Never delete or rewrite stored data or credentials on an agent's say-so. | Humans approve | M |
| L10.9 | Never delete code to finish; complete and wire it in, after proving landing. | Debris is unfinished | M |
| L10.10 | Never close a PR unmerged without a stated reason. | History reads as thrown away | M |
| L10.11 | Never edit /opt/autobot/ or run repo code on the workstation. | Deployment differs | M |
| L10.12 | Never tick an AC without code evidence from base. | A tick is a claim | M |
| L10.13 | Never reconstruct an identifier to fill a field; look it up. | A wrong id executes | M |

## Generated-file conflicts (stack-land, #158, #180, #181)

A member whose only conflict is a `GENERATED_FILES` entry is deferred to the next stack (#158). `GENERATED_FILES` has
one home: `scripts/stack_regen.py`. In-stack regeneration is tracked in #181.

## Glossary

| Term | Meaning |
|---|---|
| stack | Branch `stack/<id>`: main plus up to 8 PR heads as no-ff merges; its one ci.yml run is the only CI |
| land-next | Label on PRs admitted to the landing order; orders the stack, it is not a CI gate |
| ready | A PR meeting L2.2 to L2.8 at its current head |
| signed | A PR with a ledger approve at its head (carried across a pure sync) |
| pure-sync | A bot merge of main into a PR whose only parents are its previous head and a main commit |
| passenger | A fix riding on another open PR instead of opening its own |
| host PR | The open PR the coordinator names to carry passengers |
| proof table | The "Requirement proofs" table in the PR body: one row per AC, file:line, argument, reviewer |
| findings gate | `pr-blocking-findings` check that must pass before a merge |
| pre-flight | Per-PR full CI before stacking; abolished (L4.1) |
| preboard | Advisory cheap guard lane per member head; superseded by the stack run |
| sidepiece | The self-hosted runner host (label `autobot-heavy`); trusted runs only (L8) |
| trusted run | A run of code we authored (own branches, stacks, main); never forks |
| unblocker lane | `ledger set --batch unblocker`: PRs that go ahead of arrival order |
| order.json, deps.json | Coordinator state: explicit landing order and per-PR pins it must wait for |
| hold, slot | Hold `ci-slot:N` (old 2-slot model); a `[ci]` reason prefix ranks it CI-process in the trim |
| ci-red | Label plus record that ejects a culprit PR from stacking until its head changes |
| carry | Re-using an approve at a later head that only adds main merges |
| tick | One pass of `pr-coordinator` |
| throttle | No new PRs while 25 or more are open |
| M4 | Milestone "Deforking and deduplication"; includes CI-platform and generated-files work |
| external PR | A PR from a fork or non-owner author; needs our recorded approval |
| train | A batch of PRs landed as one merge; not used (L6.6) |

## Open conflicts - owner decides

none

C1 to C10 were resolved by the owner on 12-09. Each resolution is a normal row
(L1.4, L1.5, L1.6, L1.11, L1.21, L1.24, L2.19, L3.5, L5.1, L5.10, L6.3, L6.5,
L6.7, L6.10, L6.11, L7.6, L8.8); each losing reading is listed under Superseded.

## Superseded (do not follow)

| Old rule | Replaced by | Date |
|---|---|---|
| Max 2 PRs in CI; 2 slots; never idle (min(N,2) running) | Stack run only (L4.1); stack of 8 (L3.2) | 12-09 |
| Pre-flight uncapped; pre-flight width 4 or all; tiered pre-flight admission | No pre-flights (L4.1) | 12-09 |
| Pre-flight / preboard guard stage before boarding | Stack run is the gate | 12-09 |
| CI on main pushes, syncs and release | None (L4.2) | 12-09 |
| Sync main before every CI run; never run CI on a behind head | Behind is fine (L3.5) | 12-09 |
| Stack of up to 4 | Up to 8 (L3.2) | 12-08 |
| Milestone-first landing | Arrival order (L1.2) | 11-28 |
| No cap on open PRs; long queue is no reason to stop opening PRs | Throttle at 25 (L1.11) | 11-29 |
| Merge trains of 3 to 5 PRs; trainmaster; trains with PR numbers | No trains (L6.6) | 12-07 |
| Land one PR to completion, keeping its slot through red | Eject and restack (L5.4) | 12-09 |
| Cancel CI at first red; fail fast keeping cheap checks | Let a red stack finish (L5.1) | 12-09 |
| Own PRs re-signed after each sync | Carry (L3.6), quality merge (L6.5) | 11-28 |
| Only `land-next` PRs run any pull_request workflow | Stack-only CI; label orders the stack | 12-09 |
| Merge needs "not behind base" (confirmed 12-09: L3.1, L3.5) | Stack tests PR plus main (L3.5) | 12-07 |
| Pass full local `pre-commit run` or repo_tests before ready | No local runs (L2.19) | 11-26 |
| `Closes #N` per delivered passenger | `Refs #N`, close with evidence (L2.18) | 12-07 |
| Ownerless PRs go to the tool-approval session | Coordinator owns them (L3.12) | 11-28 |
| Same file may overlap while a trainmaster is claimed | Fold shared-file PRs (L1.15) | 12-06 |
| Open a new PR for a CI-process fix after an overlap check | Ride the PR owning ci.yml (L4.12) | 12-09 |
| Report to the d0 coordinator session | Report to the current coordinator | 12-09 |
| HEAVY_RUNNER off, hosted only (verify the variable's value) | Trusted jobs self-hosted (L8.1) | 12-09 |
| C1 reading: Claude-instruction-file PRs first | CI PRs, then M4, then arrival (L1.5, L1.4, L1.6) | 12-09 |
| C2 reading: CI PR admin-merged without a stack run | Stack run always; force = priority (L6.7, L6.3) | 12-09 |
| C3 reading: main-blocker may open a new PR above 25 open | Fix rides the owning PR (L1.11, L5.10) | 12-09 |
| C4 reading: release needs a green main CI run at the tip | Release-eligible stack check (L6.10, L6.11) | 12-09 |
| C5 reading: own PRs board on quality alone, no approve | Approve at head or via pure syncs (L6.5) | 12-09 |
| C6 reading: no test runs anywhere but CI (row 32) | Targeted runs on the runner host only (L8.8, L2.19) | 12-09 |
| C7 reading: cancel heavy jobs at first failure, keep cheap ones | Red stack runs to completion (L5.1) | 12-09 |
| C8 reading: auto-sync land-next PRs unless green | Never sync to be current; sync at build (L3.5, L7.6) | 12-09 |
| C9 reading: docs-only PR needs no co-boarding (slot gate) | Docs-only PR boards with code PRs (L1.21) | 12-09 |
| C10 reading: passengers never ride a land-next PR | Any same-component open PR (L1.24) | 12-09 |
