# Landing rulebook

The ONE canonical rulebook for queueing, CI, stacks and landing PRs. Read top to bottom; cite rules by ID (L5.2).
A rule is one imperative row. Where two dated rules disagreed, the newest dated owner rule won; where they still
disagree it is listed under "Open conflicts" and is NOT decided here. Rules replaced by newer ones are listed under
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
| L1.4 | Put M4 PRs ahead of non-M4 PRs; keep arrival order inside M4. | M4 speeds every later PR | PC, M |
| L1.5 | Put CI-process and CI-workflow PRs ahead of the FIFO. | A broken pipeline taxes all | M |
| L1.6 | Put PRs editing Claude instruction files in the unblocker lane. | They steer every session | LG set --batch |
| L1.7 | Count a live foreign slot hold as ahead; skip a stale one. | A dead session must not jam | PC |
| L1.8 | Park a release promotion last: no slot, no CI dispatch. | main already proved it | PC |
| L1.9 | Keep a draft, conflicting or red PR's place, but out of the stack. | Its place is earned | SL, PC |
| L1.10 | Keep one stack always running and on course; build the next at once. | Else nothing lands | M |
| L1.11 | Open no new PR while 25 or more PRs are open; drain the queue. | Backlog outran landing | WF notice |
| L1.12 | Ride security and owner-approved work on a same-component open PR. | Throttle | M |
| L1.13 | Ask the coordinator for the host PR; push only a branch until named. | One owner of the chain | M |
| L1.14 | Keep a PR at 100 files or fewer. | One reviewable landing unit | M |
| L1.15 | Fold open PRs sharing a hand-written file into the earliest one. | No conflict rounds | M |
| L1.16 | Exempt generated and shared-record files from the fold (L1.15). | They regenerate | M |
| L1.17 | Give each PR its passengers at creation; never repack into trains. | A train is a bigger PR | M |
| L1.18 | Share one PR for frontend and backend only for the same problem. | Fast frontend CI | M |
| L1.19 | Batch unrelated frontend-only fixes only if no backend file changes. | Cheap CI scope | M |
| L1.20 | Label each PR with its issue's milestone and phase at creation. | Findable by milestone | M |
| L1.21 | Make a docs-only PR a passenger while other PRs are open. | Docs take no slot alone | M |
| L1.22 | Open a PR only for work meant to merge; no probe PRs. | Closed-unmerged is waste | M |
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
| L2.19 | Run no local test, suite or guard; CI is the gate (pre-push guards exempt). | Duplicates CI | M |
| L2.20 | Push with --no-verify only as its own command, never after a commit. | Hook blocks chained form | HK |
| L2.21 | Tell the owning session before fixing in its PR, and with the new head. | No colliding pushes | M |

## 3 Stack build

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L3.1 | Admit only: open, ready, mergeable, no hold, approve at head, no ci-red. | Only landable PRs | SL --plan |
| L3.2 | Stack at most 8 PRs per run, in landing order. | Owner raised 4 to 8 | SL --max |
| L3.3 | Build as no-ff merges on current main on branch stack/ID. | Tests PR plus main | SL --build |
| L3.4 | Admit a signed, conflict-free PR without any pre-flight result. | No per-PR CI | SL |
| L3.5 | Admit a PR behind main; never sync or re-run only to be 0-behind. | Stack tests the merge | SL |
| L3.6 | Carry an approve over a clean main merge or empty start-CI commit. | Syncs add no code | LG carry, PC |
| L3.7 | Trust a bot head only if it is a pure sync merge. | Else unreviewed code | SL stack_ours |
| L3.8 | Treat a stack containing any external PR as untrusted (hosted). | Fork code never self-hosted | SL |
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

## 5 Red stack

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L5.1 | Let a red stack run finish; never cancel it at the first red job. | Early cancel hid failures | M |
| L5.2 | Read every failed job and the guard results before fixing anything. | One fix per cycle is slow | SL --status |
| L5.3 | Fix all failures of a member in ONE push. | Each cycle costs a full run | M |
| L5.4 | Eject the culprit (ci-red plus record); restack the rest at once. | One red must not stop all | SL --split |
| L5.5 | Bisect a red stack with --split; land the green prefix. | Partial progress | SL --split |
| L5.6 | Re-run an infra-only failure once; a second failure is real. | Runner flakes | PC |
| L5.7 | On a known-flake match, fix the root cause in the same turn. | Sightings raise priority | M |
| L5.8 | Treat a failure on 2+ PRs as one shared cause: one fix, front of queue. | Fix once | M |
| L5.9 | Confirm red from the check-runs API before acting. | Ledger red can be stale | M |
| L5.10 | Split reviewed main-fix commits out of a carrier needing a fix round. | Main stays red otherwise | M |

## 6 Landing

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L6.1 | Land only after a green stack run, findings gate, proof-check, live re-verify. | Gates go stale | SL --land |
| L6.2 | Merge each PR separately, in order, with --match-head-commit. | History per PR | SL --land |
| L6.3 | Use --admin only to pass the external-contributor review rule, never CI. | Owners approve | SL, SM |
| L6.4 | Assert main's tree equals the stack's tree after the merges. | Proves what was tested | SL --land |
| L6.5 | Merge own PRs on quality: green stack, threads resolved, proofs, reviewer. | No re-sign after sync | SL |
| L6.6 | Treat each PR (100 files or fewer) as its own landing unit; no trains. | Trains couple failures | SL |
| L6.7 | Land a CI-workflow PR in a solo stack if it must not wait. | Force = priority, not skips | M |
| L6.8 | Merge a dev-skills PR once hooks pass (--admin, match head, base release). | Hooks run the suite | HK |
| L6.9 | Fast-forward the installed dev-skills checkout after its merge. | Tools run new code | M |
| L6.10 | Promote a release only from a main SHA that already passed CI. | main proved it | PC, M |
| L6.11 | Dispatch main-to-release sync only at a green main tip; owner merges. | Sync takes main's tip | M |
| L6.12 | Review a member whose head missed the landed stack; never close it. | Extra commits are work | M |

## 7 After landing

| ID | Rule | Why | Enforced by |
|---|---|---|---|
| L7.1 | Remove land-next from landed PRs and from any a refused land left. | Stale slot label | SL |
| L7.2 | Close the issue at the merge, with per-AC code evidence from base. | Merging does not close | M |
| L7.3 | Report each landing and each red to the owning session. | Owners stay informed | PC attention |
| L7.4 | Check main after a merge changing a counted population; re-pin on a PR. | Reach-floor fails on main | M |
| L7.5 | Run a real Release run after a release.yml change; trace later steps first. | PR CI never runs it | M |
| L7.6 | Skip auto-sync for a land-next PR whose ci.yml run is green or running. | Sync discarded green runs | WF |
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
| L8.8 | Run targeted tests (touched files plus their guards) on the runner host only. | Never the workstation | M |
| L8.9 | Run them only in an existing venv; never pip install, clone, bundle there. | Load took the host down | M |
| L8.10 | Let CI take priority on the runner host; clean your own scratch. | Shared capacity | M |
| L8.11 | Keep runner /tmp on disk; install there any dependency hosted images carry. | OOM and false reds | M |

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
| hold, slot | A ledger hold `ci-slot:N`; the old 2-slot model that stacks replaced |
| ci-red | Label plus record that ejects a culprit PR from stacking until its head changes |
| carry | Re-using an approve at a later head that only adds main merges |
| tick | One pass of `pr-coordinator` |
| throttle | No new PRs while 25 or more are open |
| M4 | Milestone "Deforking and deduplication"; includes CI-platform and generated-files work |
| external PR | A PR from a fork or non-owner author; needs our recorded approval |
| train | A batch of PRs landed as one merge; not used (L6.6) |

## Open conflicts - owner decides

Rules below still pull against each other. Until decided, apply the stricter reading and ask.

| ID | Question | Reading A | Reading B |
|---|---|---|---|
| C1 | Rank of lanes ahead of arrival order | 11-26 Claude edits first | 12-07 M4 first; 12-08 CI first |
| C2 | CI-workflow PR admin-merged without a stack run? | 12-08 yes, any means | 12-09 CI only on stack |
| C3 | May a main-blocker open a NEW PR above 25 open PRs? | 11-30, 12-01 split-out: yes | 12-08 even live defects: no |
| C4 | Release needs green main CI at the tip; main runs none | 11-30, 12-08 need it | 12-09 no CI on main pushes |
| C5 | Do own PRs need a ledger approve to enter a stack? | 11-28 no, quality only | 12-07 and SL: signed at head |
| C6 | Are targeted runs on the runner host allowed? | row 32, CLAUDE.md: no local runs | 12-08, 12-09: yes there |
| C7 | Should CI cancel heavy jobs at the first failure? | 12-05 yes, keep cheap jobs | 12-09 never cancel a red stack |
| C8 | Does auto-sync of land-next PRs still run? | 11-18, 12-07 sync, skip green | 12-09 never sync for 0-behind |
| C9 | Does "docs never ride alone" survive 8-PR stacks? | 10-25 yes (slot-based gate) | 12-09 stack model |
| C10 | Who hosts passengers if all admitted PRs hold land-next? | 11-29 never on it | 12-09 it only orders |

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
| Merge needs "not behind base" | Stack tests PR plus main (L3.5) | 12-07 |
| Pass full local `pre-commit run` or repo_tests before ready | No local runs (L2.19) | 11-26 |
| `Closes #N` per delivered passenger | `Refs #N`, close with evidence (L2.18) | 12-07 |
| Ownerless PRs go to the tool-approval session | Coordinator owns them (L3.12) | 11-28 |
| Same file may overlap while a trainmaster is claimed | Fold shared-file PRs (L1.15) | 12-06 |
| Open a new PR for a CI-process fix after an overlap check | Ride the PR owning ci.yml (L4.12) | 12-09 |
| Report to the d0 coordinator session | Report to the current coordinator | 12-09 |
| HEAVY_RUNNER off, hosted only (verify the variable's value) | Trusted jobs self-hosted (L8.1) | 12-09 |
