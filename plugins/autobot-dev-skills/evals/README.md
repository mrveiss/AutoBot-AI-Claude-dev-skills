# Skill description evals (#254)

Each router skill has case directories `<skill>-fires-N` (a prompt the skill must load for) and
`<skill>-quiet-N` (an adjacent request it must stay out of). A case is the `claude plugin eval` layout:
`prompt.md` plus `graders/criteria.md` (an `llm` grader). `scripts/tests/skill_description_lint_test.py`
checks that every skill has at least one of each; it does not run them.

Format source: `claude plugin eval --help` and `claude plugin eval init --bare` (CLI 2.1.353). The layout and
front matter keys were copied from that scaffold. Unverified: whether the llm grader sees that the Skill
tool was called; a `tool_used: Skill` grader exists per the help text, but its keys were not confirmed.

Never run in CI: a run costs tokens. Run on demand, one skill at a time:

    claude plugin eval plugins/autobot-dev-skills --case '<skill>-*'

Every reported fire rate carries the CLI version (`claude --version`) and the model it ran on; a rate without
both is not evidence. The CLI writes results to `evals/results/` (created by the first run).

Defaults: `--runs 3`, `--threshold 1.0`; fire rates rarely reach 1.0, so report the rate, not pass/fail.
The default `with-without` ablation runs a no-plugin baseline arm: it fails every "fires" case by design, which is
not a regression.

Description changes rejected on this evidence go to `rejected-description-changes.md` (append-only).
