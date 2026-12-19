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
HEAD = ("##[group]Run npm run lint", "##[endgroup]", "", "> autobot-vue@0.0.1 lint", "> run-s lint:oxlint", "",
        "> autobot-vue@0.0.1 lint:oxlint", "> oxlint . -D correctness --ignore-path .gitignore", "")
TAIL = ("", "Found 0 warnings and 1 error.", "Finished in 164ms on 2231 files with 96 rules using 4 threads.",
        'ERROR: "lint:oxlint" exited with 1.')
EXIT = "##[error]Process completed with exit code 1."
END = "2026-12-19T10:00:09Z Post job cleanup.\n"


def stamp(lines):
    return "".join(f"2026-12-19T10:00:{i % 60:02d}.1234567Z {l}\n" for i, l in enumerate(lines)) + END


def log(*errs, head=HEAD, tail=TAIL):
    return stamp(head + tuple(errs) + tail + (EXIT,))


def read(*errs, files=FILES, tree=TREE, text=None):
    res = SL.parse_job_log(log(*errs) if text is None else text)
    cases = SL.attribute_cases(res, files, tree) if not res["gap"] else []
    return res, cases, (SL.attribute_log(res, files, tree) if cases else {})


def refusal(*errs, text=None):
    res, cases, who = read(*errs, text=text)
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
        tail = ("", "Found 0 warnings and 2 errors.") + TAIL[2:]
        _, _, who = read(text=log("##[error]src/utils/escapes.ts:3:1: no-a",
                                  "##[error]src/utils/escapes.ts:9:2: no-b", tail=tail))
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

    def test_two_exit_annotations_are_a_gap(self):
        e = "##[error]src/utils/escapes.ts:3:1: no-a"
        t = stamp(HEAD + (e,) + TAIL + (EXIT, "##[group]Run ./deploy.sh", "##[endgroup]", "deploy failed", EXIT))
        res, _, who = read(text=t)
        self.assertNotEqual(res["gap"], "")
        self.assertEqual(who, {})

    def test_annotations_of_a_passing_step_then_a_plain_failure_are_a_gap(self):
        e = "##[error]src/utils/escapes.ts:3:1: no-a"
        t = stamp(HEAD + (e,) + TAIL + ("##[group]Run npm run build", "##[endgroup]", "build exploded", EXIT))
        res, _, who = read(text=t)
        self.assertNotEqual(res["gap"], "")
        self.assertEqual(who, {})

    def test_a_plain_failure_beside_annotations_in_the_same_step_is_a_gap(self):
        res, _, who = read("##[error]src/utils/escapes.ts:3:1: no-a", "Segmentation fault: oxlint died")
        self.assertNotEqual(res["gap"], "")
        self.assertEqual(who, {})

    def test_a_non_linter_step_with_annotations_is_a_gap(self):
        head = ("##[group]Run ./deploy.sh", "##[endgroup]", "> deploy@1 run")
        res, _, who = read(text=log("##[error]scripts/deploy.js:3: boom", head=head, tail=()))
        self.assertIn("exactly one oxlint/eslint command", res["gap"])
        self.assertEqual(who, {})

    def test_a_working_directory_is_taken_from_the_failing_step(self):
        head = ("##[group]Run npm run lint", "  working-directory: autobot-frontend", "##[endgroup]") + HEAD[2:]
        res, _, who = read(text=log("##[error]src/utils/escapes.ts:3:1: no-a", head=head))
        self.assertEqual((res["gap"], res["lint"][0][2], who), ("", FE, {1: [MINE]}))

    def test_a_second_banner_and_build_output_after_the_lint_is_a_gap(self):
        tail = TAIL + ("", "> autobot-vue@0.0.1 build", "> vite build", "error during build: boom")
        res = SL.parse_job_log(log("##[error]src/utils/escapes.ts:3:1: no-a", tail=tail))
        self.assertIn("does not read", res["gap"])
        self.assertEqual(res["lint"], [])

    def test_a_table_line_after_the_annotations_is_a_gap(self):
        res = SL.parse_job_log(log("##[error]src/utils/escapes.ts:3:1: no-a", tail=TAIL + ("| a | b |", "  12 | x")))
        self.assertNotEqual(res["gap"], "")

    def test_an_x_tsc_line_is_a_gap(self):
        res = SL.parse_job_log(log("##[error]src/utils/escapes.ts:3:1: no-a", "x tsc(TS2304): Cannot find name"))
        self.assertNotEqual(res["gap"], "")

    def test_a_found_count_that_differs_from_the_annotations_is_a_gap(self):
        tail = ("", "Found 0 warnings and 2 errors.") + TAIL[2:]
        res = SL.parse_job_log(log("##[error]src/utils/escapes.ts:3:1: no-a", tail=tail))
        self.assertIn("differs from the annotations", res["gap"])

    def test_a_run_s_exit_line_for_another_script_is_a_gap(self):
        tail = TAIL[:-1] + ('ERROR: "build" exited with 1.',)
        res = SL.parse_job_log(log("##[error]src/utils/escapes.ts:3:1: no-a", tail=tail))
        self.assertNotEqual(res["gap"], "")

    def test_two_linter_command_lines_are_a_gap(self):
        res = SL.parse_job_log(log("##[error]src/utils/escapes.ts:3:1: no-a", head=HEAD + ("> eslint .",)))
        self.assertNotEqual(res["gap"], "")


    def test_a_single_package_banner_before_the_linter_is_covered(self):
        head = ("##[group]Run npm run lint:oxlint", "##[endgroup]", "> autobot-vue@0.0.1 lint:oxlint",
                "> oxlint . -D correctness")
        tail = ("", "Found 0 warnings and 1 error.", "Finished in 1ms on 2 files with 96 rules using 4 threads.")
        res = SL.parse_job_log(log("##[error]src/utils/escapes.ts:3:1: no-a", head=head, tail=tail))
        self.assertEqual(res["gap"], "")

    def test_the_run_s_shape_of_the_real_log_is_covered(self):
        self.assertEqual(SL.parse_job_log(log("##[error]src/utils/escapes.ts:3:1: no-a"))["gap"], "")

    def test_an_extra_package_banner_in_front_is_a_gap(self):
        head = HEAD[:2] + ("> autobot-vue@0.0.1 build", "> vite build") + HEAD[2:]
        res = SL.parse_job_log(log("##[error]src/utils/escapes.ts:3:1: no-a", head=head))
        self.assertIn("does not read", res["gap"])

    def test_a_bare_banner_before_the_linters_banner_is_a_gap(self):
        head = HEAD[:2] + ("> autobot@1 build",) + HEAD[2:]
        self.assertNotEqual(SL.parse_job_log(log("##[error]src/utils/escapes.ts:3:1: no-a", head=head))["gap"], "")

    def test_a_run_s_line_not_listing_the_linters_script_is_a_gap(self):
        head = tuple(l.replace("run-s lint:oxlint", "run-s lint:eslint") for l in HEAD)
        res = SL.parse_job_log(log("##[error]src/utils/escapes.ts:3:1: no-a", head=head))
        self.assertIn("does not read", res["gap"])


if __name__ == "__main__":
    unittest.main()
