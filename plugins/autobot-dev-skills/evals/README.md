# Skill description evals (#254)

`<skill>.json` holds paired cases for each router skill: `fires` prompts the skill must load for, and `quiet`
prompts for an adjacent skill that it must stay out of. `scripts/tests/skill_description_lint_test.py` checks
that every skill has at least one of each; it does not run the evals.

Never run in CI: an eval run costs tokens. Run on demand, once with the plugin and once without:

    claude plugin eval plugins/autobot-dev-skills/evals/<skill>.json

Every reported fire rate carries the CLI version (`claude --version`) and the model it ran on; a rate without
both is not evidence. Record results under `results/` in the form `<date> <CLI version> <model> <skill> <fires>/<n>`.

Description changes rejected on this evidence go to `rejected-description-changes.md` (append-only).
