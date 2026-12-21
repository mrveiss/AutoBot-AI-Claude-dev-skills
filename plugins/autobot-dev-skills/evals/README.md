# Skill description evals (#254)

Each router skill has case directories `<skill>-fires-N` (a prompt the skill must load for) and
`<skill>-quiet-N` (an adjacent request it must stay out of). A case is the `claude plugin eval`
layout: `prompt.md` (`max_turns: 6`) plus `graders/skill-call.md`, a `tool_used` grader on the Skill tool
whose `input_match` names the skill: `min: 1` on fires cases, `min: 0` / `max: 0` on quiet cases.
`scripts/tests/skill_description_lint_test.py` checks that every skill has at least one of each; it does not run them.

Format source: `claude plugin eval --help` and `claude plugin eval init --bare` (CLI 2.1.353). The layout and
front matter keys were copied from that scaffold. An `llm` grader does NOT see the Skill tool call (first run,
2026-12-21, CLI 2.1.353): the trace showed the Skill call in 6/6 `debug-fires-*` runs and the judge voted FAIL
in all 6, so the cases use `tool_used` instead. `max_turns: 6` leaves room for the Skill call, the reference
read and a lookup before the answer (the earlier 3 cut every fires run off), and lets a late wrong fire on a
quiet case show up.

Never run in CI: a run costs tokens. Run on demand, one skill at a time:

    claude plugin eval plugins/autobot-dev-skills --case '<skill>-*' --ablation none

Every reported fire rate carries the CLI version (`claude --version`) and the model it ran on; a rate without
both is not evidence. The CLI writes raw output to `evals/results/<timestamp>/` (git-ignored); the hand-written
`results/<date>.md` summary is tracked.

Defaults: `--runs 3`, `--threshold 1.0`; fire rates rarely reach 1.0, so report the rate, not pass/fail.
Use `--ablation none`. Under the default `with-without`, a `tool_used: Skill` grader is with-only and
unscored, and the no-plugin baseline arm can never fire, so it adds cost and no routing signal.

Description changes rejected on this evidence go to `rejected-description-changes.md` (append-only).
