# Skill description evals (#254)

Each router skill has case directories `<skill>-fires-N` (a prompt the skill must load for) and
`<skill>-quiet-N` (an adjacent request it must stay out of). A case is the `claude plugin eval` layout:
`prompt.md` plus `graders/criteria.md` (an `llm` grader). `scripts/tests/skill_description_lint_test.py`
checks that every skill has at least one of each; it does not run them.

Format source: `claude plugin eval --help` and `claude plugin eval init --bare` (CLI 2.1.353). The layout and
front matter keys were copied from that scaffold. The llm grader does NOT see the Skill tool call (run of
2026-12-21, CLI 2.1.353, `results/2026-12-21.md`): the trace showed the Skill call in 6/6 `debug-fires-*`
runs and the judge voted FAIL in all 6. "Fires" cases need a `tool_used: Skill` grader (named in the help
text; its keys are not confirmed) and a `max_turns` above 3, which every fires run hit.

Never run in CI: a run costs tokens. Run on demand, one skill at a time:

    claude plugin eval plugins/autobot-dev-skills --case '<skill>-*'

Every reported fire rate carries the CLI version (`claude --version`) and the model it ran on; a rate without
both is not evidence. The CLI writes results to `evals/results/` (created by the first run).

Defaults: `--runs 3`, `--threshold 1.0`; fire rates rarely reach 1.0, so report the rate, not pass/fail.
The default `with-without` ablation runs a no-plugin baseline arm: it fails every "fires" case by design, which is
not a regression.

Description changes rejected on this evidence go to `rejected-description-changes.md` (append-only).
