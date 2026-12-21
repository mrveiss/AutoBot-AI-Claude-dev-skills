"""scripts/precommit/check-skill-descriptions.py (#254): length, trigger clause, line budget, real skills pass."""
import importlib.util, unittest
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "precommit" / "check-skill-descriptions.py"
spec = importlib.util.spec_from_file_location("check_skill_descriptions", PATH)
LINT = importlib.util.module_from_spec(spec)
spec.loader.exec_module(LINT)
REPO = Path(__file__).resolve().parents[2]


def skill(desc, body_lines=3):
    return f"---\nname: x\ndescription: {desc}\n---\n" + "line\n" * body_lines


class Problems(unittest.TestCase):
    def test_good_description_passes(self):
        self.assertEqual(LINT.problems("p", skill("Use when testing things.")), [])

    def test_missing_description_fails(self):
        self.assertIn("no frontmatter description", LINT.problems("p", "---\nname: x\n---\nbody\n")[0])

    def test_over_length_fails(self):
        out = LINT.problems("p", skill("Use for " + "a" * LINT.MAX_DESC))
        self.assertTrue(any("chars >" in o for o in out))

    def test_no_trigger_clause_fails(self):
        out = LINT.problems("p", skill("Implements things."))
        self.assertTrue(any("trigger clause" in o for o in out))

    def test_use_when_mid_sentence_is_a_trigger(self):
        self.assertEqual(LINT.problems("p", skill("Router for X. Use when Y happens.")), [])

    def test_line_budget_fails(self):
        out = LINT.problems("p", skill("Use for x.", LINT.MAX_LINES))
        self.assertTrue(any("lines >" in o for o in out))

    def test_line_count_is_lines_not_newlines(self):
        at_budget = skill("Use for x.", LINT.MAX_LINES - 4)       # 4 frontmatter lines + body = MAX_LINES
        self.assertEqual(len(at_budget.splitlines()), LINT.MAX_LINES)
        self.assertEqual(LINT.problems("p", at_budget), [])

    def test_folded_description_is_joined(self):
        text = "---\nname: x\ndescription: >\n  Use when\n  folded.\n---\n"
        self.assertEqual(LINT.description(text), "Use when folded.")


class RealSkills(unittest.TestCase):
    def test_every_skill_in_the_repo_passes(self):
        found = []
        for p in REPO.glob("plugins/*/skills/*/SKILL.md"):
            found += LINT.problems(p, p.read_text(encoding="utf-8"))
        self.assertEqual(found, [])

    def test_every_router_skill_has_a_fires_and_a_quiet_case(self):
        for p in REPO.glob("plugins/*/skills/*/SKILL.md"):
            evals, name = p.parents[2] / "evals", p.parent.name
            for kind in ("fires", "quiet"):
                self.assertTrue(list(evals.glob(f"{name}-{kind}-*/prompt.md")), f"{name} {kind}")
                self.assertTrue(list(evals.glob(f"{name}-{kind}-*/graders/*.md")), f"{name} {kind} graders")


if __name__ == "__main__":
    unittest.main()
