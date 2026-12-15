"""stack-land --partial attribution of vitest failures (#225): FAIL case lines of the failing step, the spec path
resolved against the step's working directory and the tip's files, the parsed count checked against the
`Tests  N failed` summary, and every member touching frontend-affecting files a co-culprit (the tsc rule).
The real job log (trimmed, redacted) is real_ci_fixtures/job_vitest.log."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, unittest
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

    def test_a_pytest_job_and_a_lint_job_are_read_as_before(self):
        text = fixture().replace(" FAIL  ", " FALL  ")                                # no vitest case line left
        self.assertIn("no pytest failed/error count", SL.parse_job_log(text)["gap"])


if __name__ == "__main__":
    unittest.main()
