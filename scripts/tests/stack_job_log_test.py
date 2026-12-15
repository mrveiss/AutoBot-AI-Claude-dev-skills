"""stack-land --partial job-log reading (#218): the raw fetch, the one ANSI strip, tsc / flake8 lines read only from the
failing step, lint paths resolved to exactly one repo file, tsc co-culprits, upstream-gate jobs. Pure: no network/git.
Real log shapes live in real_ci_fixtures/job_*.log (trimmed, redacted)."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
FIX = Path(__file__).resolve().parent / "real_ci_fixtures"


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_joblog", "stack-land")
END = "2026-12-15T10:00:09Z Post job cleanup.\n"
HEAD = ("##[group]Run npm run type-check", "##[endgroup]")
EXIT = "##[error]Process completed with exit code {}."
FE, SLM, BE = "autobot-frontend", "autobot-slm-frontend", "autobot-backend"
FILES = {1: {f"{FE}/src/a.ts"}, 2: {f"{SLM}/src/stores/foo.ts"}, 3: {f"{FE}/src/types/api.ts"},
         4: {f"{BE}/api/embeddings.py"}, 5: {"docs/x.md"}}
TREE = {f for fs in FILES.values() for f in fs} | {f"{FE}/src/stores/foo.ts", f"{FE}/vite.config.ts",
                                                    f"{SLM}/vite.config.ts", f"{BE}/api/t.pyi", f"{FE}/src/m.mts"}


def stamped(*lines, head=HEAD):
    return "".join(f"2026-12-15T10:00:0{i % 10}.1234567Z {l}\n" for i, l in enumerate(head + lines)) + END


def read(text, files=FILES, tree=TREE):
    res = SL.parse_job_log(text)
    cases = SL.attribute_cases(res, files, tree) if not res["gap"] else []
    return res, cases, (SL.attribute_log(res, files, tree) if cases else {})


def fixture(name):
    return (FIX / name).read_text(encoding="utf-8")


class Fetch(unittest.TestCase):
    def test_fetch_passes_allow_escape_sequences_and_returns_the_raw_text(self):
        raw = "\x1b[36;1m##[group]Run x\x1b[0m\nplain\n"
        with mock.patch.object(SL, "gh_api", return_value=(0, raw, "")) as g:
            rc, text = SL.fetch_job_log(77)
        self.assertIn("--allow-escape-sequences", g.call_args.args)
        self.assertTrue(g.call_args.args[0].endswith("/actions/jobs/77/logs"))
        self.assertEqual((rc, text), (0, raw))

    def test_attributed_jobs_reads_the_log_through_the_helper_and_the_tip_tree(self):
        log = stamped("##[error]src/a.ts(19,61): error TS2551: nope", EXIT.format(2))
        with mock.patch.object(SL, "fetch_job_log", return_value=(0, log)) as f:
            jobs = SL.attributed_jobs([(5, "vitest", "failure")], FILES, None, TREE)
        f.assert_called_once_with(5)
        self.assertEqual(jobs[0]["gap"], "")
        self.assertEqual(sorted(jobs[0]["who"]), [1, 2, 3])      # every .ts member of any package

    def test_an_empty_tip_tree_resolves_nothing(self):
        log = stamped("##[error]src/a.ts(19,61): error TS2551: nope", EXIT.format(2))
        with mock.patch.object(SL, "fetch_job_log", return_value=(0, log)):
            job = SL.attributed_jobs([(5, "vitest", "failure")], FILES, None, frozenset())[0]
        self.assertEqual(job["who"], {})
        self.assertIn("unattributed", SL.partial_plan([1], FILES, [job])[0])

    def test_a_failed_fetch_stays_a_gap(self):
        with mock.patch.object(SL, "fetch_job_log", return_value=(1, "")):
            self.assertTrue(SL.attributed_jobs([(5, "j", "failure")], FILES, None, TREE)[0]["gap"])


class Ansi(unittest.TestCase):
    def test_every_escape_family_is_stripped(self):
        escapes = ("\x1b[36;1m", "\x1b[?25l", "\x1b[2K", "\x1b]0;title\x07", "\x1b]8;;http://x\x1b\\",
                   "\x1b(B", "\x1b7")
        for esc in escapes:
            self.assertEqual(SL.ANSI_RE.sub("", f"a{esc}b"), "ab", repr(esc))

    def test_a_private_mode_escape_before_an_error_annotation_does_not_hide_it(self):
        log = stamped("src/a.ts(1,1): error TS2322: x", "\x1b[?25l##[error]FAIL something else", EXIT.format(1))
        res = SL.parse_job_log(log)
        self.assertTrue(res["gap"])

    def test_an_escape_that_survives_the_strip_is_a_gap(self):
        res = SL.parse_job_log(stamped("src/a.ts(1,1): error TS2322: x", "tail \x1b", EXIT.format(1)))
        self.assertIn("escape sequence", res["gap"])

    def test_an_ansi_escaped_ts_error_is_attributed(self):
        line = "\x1b[36;1m##[error]\x1b[0msrc/a.ts(19,61): error TS2551: nope"
        res, _, who = read(stamped(line, EXIT.format(2)))
        self.assertEqual(res["gap"], "")
        self.assertIn(1, who)


class FailingStep(unittest.TestCase):
    TS = "##[error]src/a.ts(1,1): error TS2322: x"

    def test_one_lint_line_in_the_failing_step_is_covered(self):
        res, _, who = read(stamped(self.TS, EXIT.format(2)))
        self.assertEqual((res["gap"], res["lint"]), ("", [("tsc", "src/a.ts", None)]))
        self.assertIn(1, who)

    def test_lint_lines_of_an_earlier_non_failing_step_do_not_count(self):
        log = stamped("src/a.ts(1,1): error TS2322: x (earlier step)", "##[endgroup]", "##[group]Run vitest",
                      "##[endgroup]",
                      "FAIL  tests/foo.spec.ts", "Test Files  1 failed (1)", EXIT.format(1))
        self.assertTrue(SL.parse_job_log(log)["gap"])

    def test_a_lint_line_beside_an_unannotated_failure_in_the_same_step_is_a_gap(self):
        log = stamped(self.TS[9:], "FAIL  tests/foo.spec.ts", "AssertionError: boom", EXIT.format(1))
        self.assertIn("non-lint output", SL.parse_job_log(log)["gap"])

    def test_eslint_style_output_after_the_lint_line_is_a_gap(self):
        log = stamped(self.TS[9:], f"/work/{FE}/src/b.ts", "  3:1  error  no-undef  'x'", EXIT.format(1))
        self.assertIn("non-lint output", SL.parse_job_log(log)["gap"])

    def test_two_exit_code_annotations_are_a_gap(self):
        log = stamped(self.TS, EXIT.format(2), "eslint: 3 problems", EXIT.format(1))
        self.assertIn("no single failing step", SL.parse_job_log(log)["gap"])

    def test_output_before_the_lint_lines_is_a_gap_but_an_npm_banner_is_not(self):
        ok = stamped("", "> autobot-vue@0.0.1 type-check", "> vue-tsc --noEmit", "", self.TS, EXIT.format(2))
        self.assertEqual(SL.parse_job_log(ok)["gap"], "")
        bad = stamped("eslint: 3 problems", self.TS, EXIT.format(2))
        self.assertIn("before its lint lines", SL.parse_job_log(bad)["gap"])

    def test_a_job_with_no_exit_annotation_is_a_gap(self):
        self.assertIn("no single failing step", SL.parse_job_log(stamped(self.TS))["gap"])

    def test_lint_lines_beside_pytest_failures_are_a_gap(self):
        log = stamped(self.TS, "FAILED t_x.py::test_a - boom", "=== 1 failed, 4 passed in 1.00s ===", EXIT.format(1))
        self.assertIn("beside pytest", SL.parse_job_log(log)["gap"])

    def test_an_unparsed_error_annotation_stays_a_gap(self):
        log = stamped(self.TS, "##[error]FAIL src/a.spec.ts > renders", EXIT.format(1))
        self.assertIn("no pytest failed/error count", SL.parse_job_log(log)["gap"])

    def test_a_truncated_or_incomplete_log_with_lint_lines_is_still_a_gap(self):
        line = "src/a.ts(1,1): error TS2322: x\n"
        self.assertTrue(SL.parse_job_log(line)["gap"])
        self.assertTrue(SL.parse_job_log(line + "The log was truncated\n" + END)["gap"])
        self.assertTrue(SL.parse_job_log("\x1b[0m\n")["gap"])


class Flake8(unittest.TestCase):
    HEAD = ("##[group]Run python3 -m flake8", "##[endgroup]")

    def f8(self, *lines):
        return stamped(*lines, head=self.HEAD)

    def test_a_plugin_code_pyi_and_the_total_are_parsed(self):
        log = self.f8(f"{BE}/api/embeddings.py:1:1: SIM102 nested if", f"{BE}/api/t.pyi:2:1: E501 long", "2",
                      EXIT.format(1))
        res, _, who = read(log)
        paths = [p for _, p, _ in res["lint"]]
        self.assertEqual((res["gap"], paths), ("", [f"{BE}/api/embeddings.py", f"{BE}/api/t.pyi"]))
        self.assertEqual(sorted(who), [4])

    def test_a_total_that_differs_from_the_parsed_lines_is_a_gap(self):
        log = self.f8(f"{BE}/api/embeddings.py:1:1: E501 long", "3", EXIT.format(1))
        self.assertIn("total of 3", SL.parse_job_log(log)["gap"])

    def test_a_missing_total_is_a_gap(self):
        log = self.f8(f"{BE}/api/embeddings.py:1:1: E501 long", EXIT.format(1))
        self.assertIn("total of None", SL.parse_job_log(log)["gap"])

    def test_an_indented_source_line_before_its_caret_is_accepted_an_unindented_one_is_a_gap(self):
        tail = (f"{BE}/api/embeddings.py:1:1: E501 long", "{}", "^", "1     E501 long", "1", EXIT.format(1))
        ok = stamped(*(x.format("    x = 1") for x in tail), head=self.HEAD)
        self.assertEqual(SL.parse_job_log(ok)["gap"], "")
        bad = stamped(*(x.format("error: something fatal") for x in tail), head=self.HEAD)       # Q5
        self.assertIn("non-lint output", SL.parse_job_log(bad)["gap"])


class Continuations(unittest.TestCase):
    TS = "##[error]src/stores/foo.ts(1,1): error TS2322: x"
    BANNER = ("", "> autobot-vue@0.0.1 type-check", "> vue-tsc --noEmit -p tsconfig.app.json", "")

    def gap(self, *lines, pre=()):
        return SL.parse_job_log(stamped(*pre, *lines, EXIT.format(2)))["gap"]

    def test_a_real_tsc_continuation_is_accepted(self):                                           # Q4
        self.assertEqual(self.gap(self.TS, "  Type 'string' is not assignable to type 'number'."), "")
        prop = "  Property 'x' is missing in type 'A' but required in type 'B'."
        self.assertEqual(self.gap(self.TS, prop, "    Did you mean 'y'?"), "")

    def test_an_indented_non_tsc_line_after_a_lint_line_is_a_gap(self):
        self.assertIn("non-lint output", self.gap(self.TS, "  3:1  error  no-undef 'x' is not defined"))        # Q1
        self.assertIn("non-lint output", self.gap(self.TS, "  Error: Build failed with 2 errors"))             # Q2
        self.assertIn("non-lint output", self.gap(self.TS, "    FAIL tests/a.spec.ts"))

    PROBES = ("  Cannot read properties of undefined (reading 'x')",
              "  Cannot find module './b' imported from src/a.ts",
              '  Missing script: "test"',
              "  Expected 3 assertions to be called but got 0",
              "  'foo' is not defined  no-undef",
              "  Consider adding a test",
              "  Type 'Error' thrown in test setup",
              "  Excess output: build killed",
              "  Property 'x' of undefined: test crashed",
              "  Parameter 'a' failed validation",
              "  Variable 'X' not set; exiting",
              "  Required in config: DB_URL missing",
              "  No overload matches this call.")
    REAL = ("  Type 'string' is not assignable to type 'number'.",
            "  Property 'x' is missing in type 'A' but required in type 'B'.",
            "  Property 'x' does not exist on type 'B'.",
            "  Argument of type 'A' is not assignable to parameter of type 'B'.",
            "    Types of property 'a' are incompatible.", "    Types of parameters 'p' and 'q' are incompatible.",
            "  Overload 1 of 2, '(a: string): void', gave the following error.",
            "    The expected type comes from property 'x' which is declared here on type 'T'",
            "  'x' is declared here.", "    Did you mean 'y'?",
            "  Type 'A' is missing the following properties from type 'B': x, y, z",
            "    Type 'A' is missing the following properties from type 'B': x, y",
            "  The types returned by 'f()' are incompatible between these types.",
            "    The types returned by 'f()' are incompatible between these types",
            "  Property 'x' does not exist on type 'B'. Did you mean 'y'?")

    def test_every_non_tsc_indented_probe_after_a_tsc_line_is_a_gap(self):
        for probe in self.PROBES:
            self.assertIn("non-lint output", self.gap(self.TS, probe), probe)

    def test_a_real_tsc_prefix_followed_by_other_failure_text_is_a_gap(self):
        for line in ("  Type 'a' is not assignable to type 'b' so FAIL 'x'",
                     "  Type 'a' is missing the following properties from type 'b': x\nFAIL",
                     "  The types returned by 'f' are incompatible between these types. FAIL 'x'",
                     "  'a' is declared here, build FAIL 'b'"):
            self.assertIn("non-lint output", self.gap(self.TS, line), line)

    def test_the_missing_properties_tail_is_only_a_property_list(self):
        head = "  Type 'A' is missing the following properties from type 'B': "
        for tail in ("a. FAIL tests/a.spec.ts: boom", "Error: build failed with 3 errors", "a, b FAIL x", "a b"):
            self.assertIn("non-lint output", self.gap(self.TS, head + tail), tail)
        for tail in ("a", "a, b, c", "a, b, c, and 2 more", "a, $b, c_d.", "a, b, c, and 2 more."):
            self.assertEqual(self.gap(self.TS, head + tail), "", tail)

    def test_real_tsc_elaborations_are_accepted_at_any_indent(self):
        for line in self.REAL:
            self.assertEqual(self.gap(self.TS, line), "", line)
        self.assertEqual(self.gap(self.TS, *self.REAL), "")

    def test_a_continuation_after_a_flake8_line_is_a_gap(self):
        head = ("##[group]Run flake8", "##[endgroup]")
        log = stamped(f"{BE}/api/embeddings.py:1:1: E501 long", "  Type 'x' is not assignable", "1", EXIT.format(1),
                      head=head)
        self.assertIn("non-lint output", SL.parse_job_log(log)["gap"])

    def test_the_npm_banner_is_accepted_only_in_its_shape(self):
        self.assertEqual(self.gap(self.TS, pre=self.BANNER), "")
        self.assertIn("before its lint lines", self.gap(self.TS, pre=("> FAIL build failed",)))              # Q6
        self.assertIn("before its lint lines", self.gap(self.TS, pre=("> autobot-vue@0.0.1 type-check", "x")))

    def test_a_vue_tsc_summary_table_is_accepted(self):
        self.assertEqual(self.gap(self.TS, "Found 1 error in src/stores/foo.ts:1", "", "Errors  Files",
                                  "     1  src/stores/foo.ts:1"), "")


class Resolve(unittest.TestCase):
    def test_a_suffix_that_matches_two_sub_projects_is_unattributed(self):
        res, cases, who = read(stamped("##[error]src/stores/foo.ts(1,1): error TS2322: x", EXIT.format(2)))
        self.assertEqual((res["gap"], who), ("", {}))
        self.assertEqual([c["who"] for c in cases], [{}])
        job = {"name": "j", "conclusion": "failure", "gap": "", "cases": cases, "who": who}
        self.assertIn("unattributed", SL.partial_plan([1, 2, 3], FILES, [job])[0])

    def test_the_working_directory_picks_the_one_sub_project(self):
        head = (f"##[group]Run npm run type-check", f"  working-directory: {SLM}", "##[endgroup]")
        _, cases, who = read(stamped("##[error]src/stores/foo.ts(1,1): error TS2322: x", EXIT.format(2), head=head))
        self.assertIn(2, who)
        self.assertEqual(cases[0]["who"][2], [f"{SLM}/src/stores/foo.ts"])

    def test_an_unknown_working_directory_resolves_nothing(self):
        head = ("##[group]Run npm run type-check", "  working-directory: nowhere", "##[endgroup]")
        _, _, who = read(stamped("##[error]src/a.ts(1,1): error TS2322: x", EXIT.format(2), head=head))
        self.assertEqual(who, {})

    def test_a_bare_file_in_two_sub_projects_is_unattributed(self):
        files = {1: {f"{SLM}/vite.config.ts"}, 2: {f"{FE}/vite.config.ts"}}
        _, _, who = read(stamped("##[error]vite.config.ts(1,1): error TS2322: x", EXIT.format(2)), files)
        self.assertEqual(who, {})

    def test_a_flake8_path_must_be_an_exact_repo_file(self):
        head = ("##[group]Run flake8", "##[endgroup]")
        log = stamped(f"{BE}/api/embeddings.py:3:1: E501 x", "1", EXIT.format(1), head=head)
        self.assertEqual(sorted(read(log, tree={f"vendor/{BE}/api/embeddings.py"})[2]), [])
        self.assertEqual(sorted(read(log)[2]), [4])

    def test_mts_paths_and_runner_absolute_paths_resolve(self):
        files = {1: {f"{FE}/src/m.mts"}}
        res, _, who = read(stamped("##[error]src/m.mts(1,1): error TS2322: x", EXIT.format(2)), files)
        self.assertEqual(sorted(who), [1])
        self.assertEqual(SL.resolve_lint_path("tsc", f"/r/_work/AutoBot-AI/AutoBot-AI/{FE}/src/a.ts", None, TREE),
                         f"{FE}/src/a.ts")
        self.assertIsNone(SL.resolve_lint_path("tsc", "../a.ts", None, TREE))
        self.assertIsNone(SL.resolve_lint_path("tsc", "", None, TREE))

    def test_bracket_and_paren_paths_parse(self):
        for p in ("src/pages/[id]/index.ts", "src/(app)/page.tsx"):
            self.assertEqual(SL.lint_match(f"##[error]{p}(1,2): error TS2322: x"), ("tsc", p))


class TscCoCulprit(unittest.TestCase):
    ERR = "##[error]src/a.ts(1,1): error TS2322: x"

    def who(self, other):
        files = {7: {f"{FE}/src/a.ts"}, 8: other}
        tree = {f for fs in files.values() for f in fs}
        return sorted(read(stamped(self.ERR, EXIT.format(2)), files, tree)[2])

    def test_every_ts_or_vue_member_of_any_package_is_a_co_culprit(self):
        for f in (f"{FE}/src/types/api.d.ts", f"{FE}/src/c.vue", f"{FE}/src/c.tsx", f"{FE}/src/c.mts",
                  "ts-shared/types.ts", f"{SLM}/src/z.ts"):
            self.assertEqual(self.who({f}), [7, 8], f)

    def test_the_four_bypasses_are_co_culprits(self):
        for f in ("ts-shared/types.ts", f"{FE}/package.json", f"{FE}/src/a.js", f"{FE}/tsconfig.app.json"):
            self.assertEqual(self.who({f}), [7, 8], f)

    def test_other_js_extensions_lockfiles_and_tsconfigs_anywhere_are_co_culprits(self):
        for f in (f"{FE}/x.jsx", f"{FE}/x.mjs", f"{FE}/x.cjs", f"{FE}/package-lock.json", "yarn.lock",
                  "pnpm-lock.yaml", "tsconfig.base", "libs/ui/tsconfig.json"):
            self.assertEqual(self.who({f}), [7, 8], f)

    def test_a_backend_only_member_is_not_a_co_culprit(self):
        for f in (f"{BE}/api/x.py", "docs/x.md", f"{BE}/api/t.pyi"):
            self.assertEqual(self.who({f}), [7], f)

    def test_with_no_ts_member_the_error_is_unattributed(self):
        files = {1: {f"{FE}/README.md"}}
        _, _, who = read(stamped(self.ERR, EXIT.format(2)), files, {f"{FE}/src/a.ts"})
        self.assertEqual(who, {})


class FlakeTotal(unittest.TestCase):
    HEAD = ("##[group]Run flake8", "##[endgroup]")
    L = f"{BE}/api/embeddings.py:1:1: E501 long"
    ECHO = "\u26a0\ufe0f flake8 linting issues found"

    def gap(self, *lines):
        return SL.parse_job_log(stamped(self.L, *lines, EXIT.format(1), head=self.HEAD))["gap"]

    def test_a_bare_integer_that_is_not_the_last_line_is_a_gap(self):
        self.assertIn("non-lint output", self.gap("1", "some other output"))

    def test_the_exact_workflow_echo_after_the_total_is_accepted_once(self):
        self.assertEqual(self.gap("1     E501 long", "1", self.ECHO), "")
        self.assertIn("non-lint output", self.gap("1", self.ECHO, self.ECHO))

    def test_another_tools_linting_issues_found_line_is_a_gap_anywhere(self):
        self.assertIn("non-lint output", self.gap("1", "eslint: 40 linting issues found"))            # P3
        self.assertIn("non-lint output", self.gap("stylelint: 7 linting issues found", "1"))          # P4
        self.assertIn("non-lint output", self.gap("1", "a linting issues found", "b linting issues found"))   # P6
        self.assertIn("non-lint output", self.gap("1", "flake8 linting issues found"))     # not the exact echo

    def test_the_echo_before_the_total_is_a_gap(self):
        self.assertIn("non-lint output", self.gap(self.ECHO, "1"))

    def test_a_trailer_before_the_total_is_a_gap_unless_it_is_flake8_statistics(self):
        self.assertIn("non-lint output", self.gap("Found 3 errors in 2 files", "1"))
        self.assertIn("non-lint output", self.gap("Errors  Files", "1"))
        self.assertEqual(self.gap("1     E501 long", "1"), "")

    def test_a_statistics_line_after_the_total_is_a_gap(self):
        self.assertIn("non-lint output", self.gap("1", "1     E501 long"))

    def test_a_tsc_summary_trailer_is_accepted_after_tsc_lines_only(self):
        ts = "##[error]src/a.ts(1,1): error TS2322: x"
        self.assertEqual(SL.parse_job_log(stamped(ts, "Found 1 error in src/a.ts:1", EXIT.format(2)))["gap"], "")
        self.assertIn("non-lint output", SL.parse_job_log(stamped(ts, "1     E501 long", EXIT.format(2)))["gap"])


class UpstreamGate(unittest.TestCase):
    def test_the_real_gate_log_is_upstream_only(self):
        self.assertTrue(SL.upstream_only(fixture("job_gate_upstream.log")))

    def test_a_gate_with_a_real_error_too_is_not(self):
        self.assertFalse(SL.upstream_only(stamped("##[error]upstream failed: a ended 'failure'", "##[error]boom")))
        self.assertFalse(SL.upstream_only(stamped(EXIT.format(1))))

    def test_such_a_job_is_downstream_while_another_job_fails(self):
        log = fixture("job_gate_upstream.log")
        rows = [(1, "gate", "failure"), (2, "format-lint", "failure")]
        with mock.patch.object(SL, "fetch_job_log", return_value=(0, stamped("src/a.ts(1,1): error TS2322: x",
                                                                              EXIT.format(2)))) as f:
            f.side_effect = lambda jid: (0, log if jid == 1 else stamped(FailingStep.TS[9:], EXIT.format(2)))
            jobs = SL.attributed_jobs(rows, FILES, None, TREE)
        self.assertEqual([j["name"] for j in jobs], ["format-lint"])

    def test_a_lone_gate_failure_stays_a_gap(self):
        with mock.patch.object(SL, "fetch_job_log", return_value=(0, fixture("job_gate_upstream.log"))):
            jobs = SL.attributed_jobs([(1, "gate", "failure")], FILES, None, TREE)
        self.assertTrue(jobs[0]["gap"])


class RealJobLogs(unittest.TestCase):
    """The five real jobs of the red stack run (trimmed): tsc, flake8, a guard assertion, two pytest jobs."""
    F = {23120: {f"{FE}/src/utils/documentTitle.ts"}, 22459: {f"{BE}/api/embeddings.py"},
         23184: {"autobot_shared/release_info.py"}, 22676: {f"{BE}/api/kb_agent_readers_16665_test.py",
                                                            f"{BE}/agents/base_agent_diary_owner_16968_test.py"}}

    def test_tsc_and_flake8_attribute(self):
        _, _, who = read(fixture("job_tsc.log"), self.F, {f for fs in self.F.values() for f in fs})
        self.assertEqual(sorted(who), [23120])
        res, _, who = read(fixture("job_flake8.log"), self.F, {f for fs in self.F.values() for f in fs})
        self.assertEqual((res["gap"], sorted(who)), ("", [22459]))

    def test_pytest_logs_read_without_a_gap(self):
        for name in ("job_guard.log", "job_pytest_a.log", "job_pytest_b.log"):
            res = SL.parse_job_log(fixture(name))
            self.assertEqual((name, res["gap"]), (name, ""))
            self.assertGreater(res["reported"], 0)


if __name__ == "__main__":
    unittest.main()
