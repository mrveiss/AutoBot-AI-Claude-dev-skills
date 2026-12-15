"""stack-land --partial attribution of vitest failures (#225): FAIL case lines of the failing step, the spec path
resolved against the step's working directory and the tip's files, the parsed count checked against the
`Tests  N failed` summary, and every member touching frontend-affecting files a co-culprit (the tsc rule).
The real job log (trimmed, redacted) is real_ci_fixtures/job_vitest.log."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, unittest
from unittest import mock
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
FIX = Path(__file__).resolve().parent / "real_ci_fixtures" / "job_vitest.log"
ld = importlib.machinery.SourceFileLoader("sl_vitest", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_vitest", ld))
ld.exec_module(SL)
FE = "autobot-frontend"
SPECS = ("src/composables/__tests__/useWorkflowVersions.spec.ts",
         "src/components/workflow/__tests__/WorkflowHistory.durationLabels.test.ts",
         "src/components/workflow/__tests__/WorkflowVersionHistory.spec.ts")
FILES = {1: {f"{FE}/src/components/workflow/WorkflowVersionHistory.vue"}, 2: {f"{FE}/src/stores/other.ts"},
         3: {f"{FE}/package.json"}, 4: {"autobot-backend/api/x.py"}, 5: {"docs/x.md"}}
TREE = {f for fs in FILES.values() for f in fs} | {f"{FE}/{s}" for s in SPECS}


def fixture():
    return FIX.read_text(encoding="utf-8")


def read(text):
    res = SL.parse_job_log(text)
    cases = SL.attribute_cases(res, FILES, TREE) if not res["gap"] else []
    return res, cases, (SL.attribute_log(res, FILES, TREE) if cases else {})


class Vitest(unittest.TestCase):
    def test_the_real_log_attributes_to_every_frontend_affecting_member_only(self):
        res, cases, who = read(fixture())
        self.assertEqual(res["gap"], "")
        self.assertEqual(sorted(c["name"] for c in cases), sorted(SPECS))            # three specs, five FAIL lines
        self.assertEqual(sorted(who), [1, 2, 3])                                     # .vue, .ts and package.json
        self.assertNotIn(4, who)                                                     # a backend-only member
        self.assertNotIn(5, who)
        self.assertEqual(res["lint"][0], ("vitest", SPECS[0], FE))

    def test_a_count_mismatch_is_a_gap(self):
        res, cases, who = read(fixture().replace("Tests  5 failed", "Tests  6 failed"))
        self.assertIn("vitest reported 6 failed but 5 FAIL case line(s) were parsed", res["gap"])
        self.assertEqual((cases, who), ([], {}))

    def test_a_missing_or_repeated_summary_is_a_gap(self):
        text = fixture()
        twice = text.replace(" Test Files  3", "Tests  5 failed\n Test Files  3")
        for broken in (text.replace("Tests  5 failed", "Tests  all"), twice):
            self.assertIn("no single vitest `Tests  N failed` summary", read(broken)[0]["gap"])

    def test_a_test_files_mismatch_a_file_that_did_not_load_and_another_error_are_gaps(self):
        text = fixture()
        more = text.replace("Test Files  3 failed", "Test Files  4 failed")
        self.assertIn("failed test file(s)", read(more)[0]["gap"])
        loaded = text.replace(" Test Files  3", " FAIL  src/x.spec.ts [ src/x.spec.ts ]\n Test Files  3")
        self.assertIn("a file that did not load", read(loaded)[0]["gap"])
        extra = text.replace("##[error]Process completed", "##[error]something else\n##[error]Process completed")
        self.assertIn("error annotation", read(extra)[0]["gap"])

    def test_a_spec_that_resolves_to_no_repo_file_attributes_nothing(self):
        res = SL.parse_job_log(fixture())
        who = SL.attribute_log(res, FILES, {f for fs in FILES.values() for f in fs})     # specs not in the tree
        self.assertEqual(who, {})

    def test_the_job_without_a_working_directory_resolves_by_a_unique_suffix_or_not_at_all(self):
        self.assertEqual(SL.resolve_lint_path("vitest", SPECS[0], None, TREE), f"{FE}/{SPECS[0]}")
        self.assertEqual(SL.resolve_lint_path("vitest", SPECS[0], None, TREE | {f"other/{SPECS[0]}"}), None)

    def test_unhandled_errors_with_clean_cases_are_a_gap(self):
        text = fixture()
        for extra in ("Errors  1 error", "\u23af\u23af Unhandled Errors \u23af\u23af"):
            broken = text.replace(" Test Files  3", f" {extra}\n Test Files  3")
            self.assertIn("unhandled errors", read(broken)[0]["gap"])

    def test_a_colourised_log_reads_the_same(self):
        coloured = "\n".join(f"\x1b[31m{l}\x1b[39m" if " FAIL " in l else f"\x1b[1m{l}\x1b[22m"
                             for l in fixture().splitlines()) + "\n"
        res, cases, who = read(coloured)
        self.assertEqual(res["gap"], "")
        self.assertEqual(sorted(c["name"] for c in cases), sorted(SPECS))
        self.assertEqual(sorted(who), [1, 2, 3])

    def test_the_partial_plan_does_not_land_the_vitest_culprits(self):
        res, cases, who = read(fixture())
        job = {"name": "vitest", "conclusion": "failure", "who": who, "gap": "", "cases": cases}
        why, culprits, landable = SL.partial_plan([1, 2, 3, 4, 5], FILES, [job])
        self.assertEqual((why, culprits), ("", [1, 2, 3]))
        self.assertEqual(landable, [4, 5])

    def test_any_file_of_the_frontend_package_is_a_co_culprit_and_only_outside_docs_markdown_is_clear(self):
        files = {1: {f"{FE}/src/__snapshots__/a.snap"}, 2: {f"{FE}/src/x.css"}, 3: {f"{FE}/vitest.config.mts"},
                 4: {f"{FE}/docs/guide.md"}, 5: {"docs/x.md"}, 6: {"autobot-backend/a.py"}, 7: {f"{FE}/src/a.svg"}}
        tree = set().union(*files.values()) | {f"{FE}/{SPECS[0]}"}
        who = SL.lint_who(("vitest", SPECS[0], FE), files, tree)
        self.assertEqual(sorted(who), [1, 2, 3, 4, 7])                 # a package-internal docs .md stays a co-culprit
        self.assertEqual(sorted(SL.lint_who(("tsc", SPECS[0], FE), files, tree)), [3])     # tsc: its own set only

    def test_files_outside_the_package_vitest_can_depend_on_are_co_culprits(self):
        files = {1: {".github/workflows/ci.yml"}, 2: {".nvmrc"}, 3: {".npmrc"}, 4: {"package.json"},
                 5: {"vitest.workspace.ts"}, 6: {"autobot-shared-ui/src/a.svg"}, 7: {f"{FE}/src/docs/a.md"},
                 8: {"autobot-backend/data.json"}, 9: {"scripts/x.py"}, 10: {"docs/a.md"},
                 11: {"requirements-ci/a.txt"}, 12: {"autobot-backend/openapi.yaml"}, 13: {f"{FE}/tools/gen.py"},
                 14: {"autobot-backend/api/x.py", "requirements/base.in"}}
        tree = set().union(*files.values()) | {f"{FE}/{SPECS[0]}"}
        self.assertEqual(sorted(SL.lint_who(("vitest", SPECS[0], FE), files, tree)), [1, 2, 3, 4, 5, 6, 7, 8, 12, 13])

    def test_only_a_docs_header_line_is_an_unhandled_errors_gap(self):
        text = fixture().replace(" Test Files  3", " Vitest caught an Unhandled Errors note\n Test Files  3")
        self.assertEqual(read(text)[0]["gap"], "")

    def test_land_partial_lands_only_the_landable_members(self):
        st = {"id": "x", "prs": [{"pr": n} for n in (1, 2, 3, 4, 5)], "landed": [], "base": "b", "tip": "t"}

        def land(st_, member, **k):
            st_["landed"].append(member["pr"])

        names = ("inflight_clash", "member_gates", "freeze_heads", "restore_labels", "eject_red", "retire_stack",
                 "stack_tips", "land_report", "warn_out", "save")
        with mock.patch.multiple(SL, **{n: mock.DEFAULT for n in names}), \
                mock.patch.object(SL, "land_one", side_effect=land) as lo:
            SL.inflight_clash.return_value, SL.restore_labels.return_value = {}, ([], [])
            SL.eject_red.return_value, SL.land_report.return_value = [], 0
            SL.land_partial(st, [1, 2, 3], [4, 5], [{"name": "vitest"}])
            ejected = [c.args[1]["pr"] for c in SL.eject_red.call_args_list]
        self.assertEqual([c.args[1]["pr"] for c in lo.call_args_list], [4, 5])
        self.assertEqual(ejected, [1, 2, 3])

    def test_lint_beside_vitest_cases_is_a_gap_not_a_silent_lint_answer(self):
        lines = ["src/a.ts(1,2): error TS2322: x", "FAIL  " + SPECS[0] + " > s > c"]
        with mock.patch.object(SL, "lint_gap", return_value=([("tsc", "src/a.ts", None)], "")):
            items, gap = SL.noncase_failures(lines, True)
        self.assertEqual(len(items), 1)
        self.assertIn("lint failures beside vitest failures", gap)

    def test_a_pytest_job_and_a_lint_job_are_read_as_before(self):
        text = fixture().replace(" FAIL  ", " FALL  ")                                # no vitest case line left
        self.assertIn("no pytest failed/error count", SL.parse_job_log(text)["gap"])


if __name__ == "__main__":
    unittest.main()
