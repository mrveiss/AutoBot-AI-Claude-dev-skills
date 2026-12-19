"""stack-land attribution of a lint job with no pytest summary (#246): `##[error]path:line:col: msg` annotations
(oxlint, eslint) resolve to ONE tip-tree file a member changes; a non-unique, non-member, generic or short path leaves
the job unattributed. Pure: no network/git."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("sl_lintattr", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_lintattr", ld))
ld.exec_module(SL)
FE, SLM = "autobot-frontend", "autobot-slm-frontend"
MINE, OTHER = f"{FE}/src/utils/escapes.ts", f"{SLM}/src/views/other.ts"
FILES = {1: {MINE}, 2: {OTHER}}
TREE = {MINE, OTHER, f"{FE}/src/utils/untouched.ts", f"{FE}/src/a/dup.ts", f"{SLM}/src/a/dup.ts",
        f"{FE}/src/index.ts", f"{FE}/src/x.ts"}
HEAD = ("##[group]Run npx oxlint . -D correctness", "##[endgroup]")
EXIT = "##[error]Process completed with exit code 1."
END = "2026-12-19T10:00:09Z Post job cleanup.\n"


def log(*errs, head=HEAD):
    lines = head + tuple(errs) + ("Found 0 warnings and 1 error.", EXIT)
    return "".join(f"2026-12-19T10:00:0{i % 10}.1234567Z {l}\n" for i, l in enumerate(lines)) + END


def read(*errs, files=FILES, tree=TREE):
    res = SL.parse_job_log(log(*errs))
    cases = SL.attribute_cases(res, files, tree) if not res["gap"] else []
    return res, cases, (SL.attribute_log(res, files, tree) if cases else {})


def refusal(*errs):
    res, cases, who = read(*errs)
    return SL.case_refusal([{"name": "lint", "conclusion": "failure", "gap": res["gap"], "cases": cases, "who": who}])


class LintAnnotations(unittest.TestCase):
    def test_suffix_path_of_one_member_file_attributes_to_that_member(self):
        res, cases, who = read("##[error]src/utils/escapes.ts:53:35: Unnecessary escape character '['")
        self.assertEqual((res["gap"], who), ("", {1: [MINE]}))
        self.assertEqual(refusal("##[error]src/utils/escapes.ts:53:35: Unnecessary escape character '['"), "")

    def test_exact_repo_path_and_a_missing_column_attribute(self):
        _, _, who = read(f"##[error]{MINE}:53: Unnecessary escape character '['")
        self.assertEqual(who, {1: [MINE]})

    def test_several_annotations_in_one_member_file_attribute(self):
        _, _, who = read("##[error]src/utils/escapes.ts:3:1: no-a", "##[error]src/utils/escapes.ts:9:2: no-b")
        self.assertEqual(who, {1: [MINE]})

    def test_non_unique_path_stays_unattributed(self):
        e = "##[error]src/a/dup.ts:1:1: no-x"
        self.assertEqual(read(e)[2], {})
        self.assertIn("unattributed failure", refusal(e))

    def test_non_member_path_stays_unattributed(self):
        e = "##[error]src/utils/untouched.ts:1:1: no-x"
        self.assertEqual(read(e)[2], {})
        self.assertIn("unattributed failure", refusal(e))

    def test_one_annotation_outside_the_members_leaves_the_job_unattributed(self):
        e = ("##[error]src/utils/escapes.ts:3:1: no-a", "##[error]src/utils/untouched.ts:1:1: no-b")
        self.assertIn("unattributed failure", refusal(*e))

    def test_generic_bare_name_stays_unattributed(self):
        self.assertEqual(read("##[error]index.ts:1:1: no-x", files={1: {f"{FE}/src/index.ts"}})[2], {})

    def test_an_unparsed_error_beside_the_annotations_is_a_gap(self):
        res, _, who = read("##[error]src/utils/escapes.ts:3:1: no-a", "##[error]oxlint crashed")
        self.assertNotEqual(res["gap"], "")
        self.assertEqual(who, {})


if __name__ == "__main__":
    unittest.main()
