"""stack-land: two concurrent stacks (refusal + deferral), partial land of a red stack (selection), and eligible-only
--max planning (SKIPPED instead of STOP). Pure: no network, no git."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_conc", "stack-land")


class SlotRefusal(unittest.TestCase):
    def test_default_is_two_and_env_backed(self):
        self.assertEqual(SL.MAX_CONCURRENT_STACKS, 2)

    def test_one_in_flight_allows_a_second_build(self):
        self.assertEqual(SL.slot_refusal(["s1"]), "")
        self.assertEqual(SL.slot_refusal([]), "")

    def test_a_third_concurrent_build_is_refused_with_a_clear_message(self):
        why = SL.slot_refusal(["s1", "s2"])
        self.assertIn("2 stack(s) already in flight (s1, s2)", why)
        self.assertIn("at most 2 may run concurrently", why)

    def test_limit_is_a_parameter(self):
        self.assertEqual(SL.slot_refusal(["s1", "s2"], limit=3), "")


class Overlap(unittest.TestCase):
    INFLIGHT = [("s1", {1: {"a.py", "b.py"}, 2: {"c.py"}})]

    def test_member_of_an_in_flight_stack_is_deferred(self):
        self.assertIn("member of in-flight stack s1", SL.inflight_overlap(2, ["z.py"], self.INFLIGHT))

    def test_shared_file_is_deferred_naming_file_and_member(self):
        why = SL.inflight_overlap(9, ["x.py", "c.py"], self.INFLIGHT)
        self.assertEqual(why, "shares c.py with #2 of in-flight stack s1")

    def test_disjoint_pr_is_free_and_nothing_in_flight_defers_nothing(self):
        self.assertEqual(SL.inflight_overlap(9, ["x.py"], self.INFLIGHT), "")
        self.assertEqual(SL.inflight_overlap(9, ["a.py"], []), "")

    def test_in_flight_means_dispatched_unconcluded_unfinished(self):
        st = {"run_id": 5, "prs": [{"pr": 1}], "landed": []}
        self.enterpatch = mock.patch.object(SL, "pr_merged", return_value=False)
        self.enterpatch.start()
        self.addCleanup(self.enterpatch.stop)
        with mock.patch.object(SL, "run_info", return_value=("in_progress", "", "", "")):
            self.assertTrue(SL.stack_in_flight(st))
        with mock.patch.object(SL, "run_info", return_value=("completed", "failure", "", "")):
            self.assertFalse(SL.stack_in_flight(st))
        with mock.patch.object(SL, "run_info", side_effect=SystemExit(1)):
            self.assertTrue(SL.stack_in_flight(st))          # unreadable: fail closed
        self.assertFalse(SL.stack_in_flight({**st, "run_id": None}))
        self.assertFalse(SL.stack_in_flight({**st, "landed": [1]}))
        self.assertFalse(SL.stack_in_flight({**st, "retired": {"done": True}}))


class PlanSkips(unittest.TestCase):
    def plan(self, bad, nums, mx, inflight=(), files=None):
        facts = lambda n: {"headRefOid": f"{n:040d}"}
        check = lambda n, f: ["2 unresolved review thread(s)"] if n in bad else []
        refused = []
        with mock.patch.object(SL, "pr_facts", side_effect=facts), \
                mock.patch.object(SL, "check_pr", side_effect=check), \
                mock.patch.object(SL, "behind_by", return_value=0), \
                mock.patch.object(SL, "pr_files", side_effect=lambda n: (files or {}).get(n, [])), \
                mock.patch("builtins.print") as pr:
            ok, stop = SL.plan_prs(nums, mx, refused, inflight)
        return [n for n, _ in ok], stop, refused, [str(c.args[0]) for c in pr.call_args_list]

    def test_ineligible_pr_is_skipped_and_planning_continues(self):
        ok, stop, refused, out = self.plan({2}, [1, 2, 3], 8)
        self.assertEqual((ok, stop), ([1, 3], None))
        self.assertEqual(refused, [(2, "2 unresolved review thread(s)")])
        self.assertIn("SKIPPED #2: 2 unresolved review thread(s)", out)

    def test_max_counts_eligible_members_not_input_positions(self):
        ok, _, _, out = self.plan({1, 2}, [1, 2, 3, 4, 5], 2)
        self.assertEqual(ok, [3, 4])
        self.assertIn("(--max 2: #5 not considered)", out)

    def test_nothing_eligible_is_a_stop_reason(self):
        ok, stop, _, _ = self.plan({1, 2}, [1, 2], 8)
        self.assertEqual(ok, [])
        self.assertIn("no eligible PR", stop)

    def test_in_flight_clash_is_deferred_not_failed_and_continues(self):
        ok, stop, refused, out = self.plan(set(), [1, 2, 3], 8, [("s1", {9: {"c.py"}})], {2: ["c.py"], 3: ["d.py"]})
        self.assertEqual((ok, stop, refused), ([1, 3], None, []))
        self.assertIn("DEFERRED #2: shares c.py with #9 of in-flight stack s1; next stack after it concludes", out)


class PartialSelection(unittest.TestCase):
    FILES = {1: {"a.py"}, 2: {"b.py", "t_b.py"}, 3: {"c.py"}, 4: {"b.py"}}
    ORDER = [1, 2, 3, 4]

    def job(self, who, concl="failure", name="python-suite"):
        return {"name": name, "conclusion": concl, "who": who}

    def test_landable_are_non_culprits_touching_no_failing_file_in_stack_order(self):
        why, culprits, landable = SL.partial_plan(self.ORDER, self.FILES, [self.job({2: ["t_b.py"]})])
        self.assertEqual((why, culprits), ("", [2]))
        self.assertEqual(landable, [1, 3])        # #4 shares b.py with culprit #2: untested tree, held back
        self.assertEqual(SL.partial_plan(self.ORDER, self.FILES, [self.job({2: ["b.py"]})])[2], [1, 3])

    def test_member_after_a_culprit_stays_eligible_when_it_shares_no_file(self):
        files = {1: {"a.py"}, 2: {"b.py"}, 3: {"c.py"}}
        self.assertEqual(SL.partial_plan([1, 2, 3], files, [self.job({2: ["b.py"]})])[2], [1, 3])

    def test_member_touching_a_named_file_is_held_back_even_if_unattributed(self):
        files = {**self.FILES, 3: {"c.py", "t_b.py"}}
        _, culprits, landable = SL.partial_plan(self.ORDER, files, [self.job({2: ["t_b.py"]})])
        self.assertEqual(landable, [1])          # #3 names t_b.py; #4 shares b.py with culprit #2

    def test_unattributed_failure_refuses_and_names_it(self):
        why, _, landable = SL.partial_plan(self.ORDER, self.FILES, [self.job({2: ["b.py"]}), self.job({}, name="lint")])
        self.assertIn("unattributed failure: lint", why)
        self.assertEqual(landable, [])

    def test_infra_failure_refuses(self):
        for c in ("cancelled", "timed_out", "startup_failure"):
            why, _, landable = SL.partial_plan(self.ORDER, self.FILES, [self.job({2: ["b.py"]}, c)])
            self.assertIn("infra failure", why)
            self.assertEqual(landable, [])

    def test_no_readable_failing_job_refuses(self):
        self.assertIn("cannot be attributed", SL.partial_plan(self.ORDER, self.FILES, [])[0])

    def test_two_culprits_across_jobs_and_already_landed_skipped(self):
        jobs = [self.job({1: ["a.py"]}), self.job({3: ["c.py"]}, name="vitest")]
        _, culprits, landable = SL.partial_plan(self.ORDER, self.FILES, jobs, landed=[4])
        self.assertEqual((culprits, landable), ([1, 3], [2]))

    def test_job_log_parse_feeds_attribute(self):
        log = ("2026-12-15T10:00:00.1234567Z FAILED repo_tests/t_b.py::test_x - assert\n2026-12-15T10:00:01Z E  boom\n"
               "2026-12-15T10:00:02Z ==== 1 failed in 1.00s ====\n2026-12-15T10:00:03Z Post job cleanup.\n")
        res = SL.parse_job_log(log)
        self.assertEqual(res["gap"], "")
        self.assertEqual(res["fails"], ["repo_tests/t_b.py::test_x - assert"])
        self.assertEqual(SL.attribute(res, {2: {"repo_tests/t_b.py"}, 3: {"c.py"}}, True), {2: ["repo_tests/t_b.py"]})


class FailedLinesBesideBlocks(unittest.TestCase):
    """F1: blocks exist, yet FAILED lines no block covers are cases of their own."""
    LOG = ("=== FAILURES ===\n_ test_a _\na_test.py:1: in test_a\nE boom\n_ test_c _\nc_test.py:3: in test_c\nE boom\n"
           "=== short test summary info ===\nFAILED a_test.py::test_a - boom\n"
           "FAILED b_test.py::TestB::test_b - boom\nFAILED c_test.py::test_c - boom\n"
           "=== 3 failed, 5 passed in 2.00s ===\nPost job cleanup.\n")
    FILES = {1: {"a_test.py"}, 2: {"b_test.py"}, 3: {"c_test.py"}, 4: {"d.py"}}

    def job(self, text=None):
        res = SL.parse_job_log(text or self.LOG)
        return {"name": "shard", "conclusion": "failure", "gap": res["gap"],
                "cases": SL.attribute_cases(res, self.FILES), "who": SL.attribute_log(res, self.FILES)}

    def test_the_uncovered_failed_line_is_a_case_and_its_owner_a_culprit(self):
        res = SL.parse_job_log(self.LOG)
        self.assertEqual(res["gap"], "")
        self.assertEqual(res["extra"], ["b_test.py::TestB::test_b - boom"])
        why, culprits, landable = SL.partial_plan([1, 2, 3, 4], self.FILES, [self.job()])
        self.assertEqual((why, culprits, landable), ("", [1, 2, 3], [4]))

    def test_an_uncovered_failed_line_in_nobody_s_file_refuses(self):
        text = self.LOG.replace("b_test.py::TestB", "z_test.py::TestZ")
        why = SL.partial_plan([1, 2, 3, 4], self.FILES, [self.job(text)])[0]
        self.assertIn("unattributed failure case(s)", why)

    def test_fewer_cases_than_reported_is_a_gap(self):
        text = self.LOG.replace("FAILED b_test.py::TestB::test_b - boom\n", "")
        self.assertIn("reports 3 failed but only 2", SL.parse_job_log(text)["gap"])


class CoverageMatchIsExact(unittest.TestCase):
    def blocks(self, name, loc):
        return [{"name": name, "lines": [f"{loc}:5: in f", "E boom"]}]

    def test_names_differing_only_by_a_suffix_do_not_cover_each_other(self):
        fails = ["a_test.py::test_foo - x", "a_test.py::test_foo_bar - x"]
        self.assertEqual(SL.uncovered_fails(fails, self.blocks("test_foo", "a_test.py")),
                         ["a_test.py::test_foo_bar - x"])

    def test_param_suffix_must_match_exactly(self):
        fails = ["a_test.py::test_x[a] - x", "a_test.py::test_x[b] - x"]
        self.assertEqual(SL.uncovered_fails(fails, self.blocks("test_x[a]", "a_test.py")), ["a_test.py::test_x[b] - x"])
        self.assertEqual(SL.uncovered_fails(["a_test.py::test_x - x"], self.blocks("test_x[a]", "a_test.py")),
                         ["a_test.py::test_x - x"])

    def test_class_qualified_header_covers_the_class_qualified_id(self):
        fails = ["a_test.py::TestK::test_x[a.b] - x"]
        self.assertEqual(SL.uncovered_fails(fails, self.blocks("TestK.test_x[a.b]", "a_test.py")), [])

    def test_same_file_name_in_two_directories_is_not_the_same_file(self):
        fails = ["b/test_x.py::test_t - x"]
        self.assertEqual(SL.uncovered_fails(fails, self.blocks("test_t", "a/test_x.py")), fails)
        self.assertEqual(SL.uncovered_fails(["a/test_x.py::test_t - x"], self.blocks("test_t", "a/test_x.py")), [])
        self.assertEqual(SL.uncovered_fails(["test_x.py::test_t - x"], self.blocks("test_t", "a/test_x.py")),
                         ["test_x.py::test_t - x"])


class LogCoverage(unittest.TestCase):
    END = "Post job cleanup.\n"

    def test_truncated_or_empty_or_unfinished_log_is_a_gap(self):
        self.assertTrue(SL.parse_job_log("")["gap"])
        self.assertTrue(SL.parse_job_log("FAILED a.py::t\nThe log was truncated\n" + self.END)["gap"])
        self.assertTrue(SL.parse_job_log("FAILED a.py::t\n")["gap"])          # no job-end marker

    def test_fewer_parsed_failures_than_reported_is_a_gap(self):
        log = "FAILED a.py::t1\n==== 3 failed, 9 passed in 5s ====\n" + self.END
        self.assertIn("reports 3 failed but only 1", SL.parse_job_log(log)["gap"])
        ok = "FAILED a.py::t1\nFAILED a.py::t2\n==== 2 failed, 9 passed in 5s ====\n" + self.END
        self.assertEqual(SL.parse_job_log(ok)["gap"], "")

    def test_quiet_mode_summary_without_equals_footers_is_counted(self):
        body = "=== FAILURES ===\n_ test_a _\nx.py:1: in f\n_ test_b _\ny.py:2: in g\n"
        quiet = body + "2 failed, 9 passed in 5.00s\n" + self.END
        res = SL.parse_job_log(quiet)
        self.assertEqual((res["reported"], res["gap"]), (2, ""))
        self.assertIn("reports 2 failed but only 1", SL.parse_job_log(
            quiet.replace("_ test_b _", "").replace("y.py:2: in g", "") )["gap"])

    def test_a_failing_job_with_no_failed_count_is_a_gap(self):
        res = SL.parse_job_log("FAILED a.py::t - boom\n" + self.END)
        self.assertIn("no pytest failed/error count", res["gap"])
        self.assertEqual(SL.parse_job_log("FAILED a.py::t\n" + self.END, failed=False)["gap"], "")

    def test_a_gap_makes_the_job_unattributed_and_refuses(self):
        job = {"name": "python-suite", "conclusion": "failure", "who": {}, "gap": "its log is empty, truncated"}
        why, _, landable = SL.partial_plan([1], {1: {"a.py"}}, [job])
        self.assertIn("unattributed failure: python-suite", why)
        self.assertEqual(landable, [])
        job["who"] = {1: ["a.py"]}
        self.assertIn("unattributed", SL.partial_plan([1], {1: {"a.py"}}, [job])[0])   # a gap wins over a partial match


class JobLogFetchAndLint(unittest.TestCase):
    """Real log shapes: ANSI-escaped job logs, tsc, flake8, and a guard assertion naming a file."""
    END = "2026-12-15T10:00:09Z Post job cleanup.\n"
    ESC = "\x1b[36;1m"
    RST = "\x1b[0m"
    FILES = {1: {"autobot-frontend/src/utils/documentTitle.ts"}, 2: {"autobot-backend/api/embeddings.py"},
             3: {"autobot_shared/release_info.py"}, 4: {"docs/x.md"}}

    def stamped(self, *lines):
        return "".join(f"2026-12-15T10:00:0{i}.1234567Z {l}\n" for i, l in enumerate(lines)) + self.END

    def who(self, text, files=None):
        res = SL.parse_job_log(text)
        return res["gap"], SL.attribute_log(res, files or self.FILES), res

    def test_fetch_passes_allow_escape_sequences_and_strips_ansi(self):
        raw = f"{self.ESC}##[group]Run x{self.RST}\nplain\n"
        with mock.patch.object(SL, "gh_api", return_value=(0, raw, "")) as g:
            rc, text = SL.fetch_job_log(77)
        self.assertIn("--allow-escape-sequences", g.call_args.args)
        self.assertTrue(g.call_args.args[0].endswith("/actions/jobs/77/logs"))
        self.assertEqual((rc, text), (0, "##[group]Run x\nplain\n"))

    def test_attributed_jobs_reads_the_log_through_the_helper(self):
        log = self.stamped("##[error]src/utils/documentTitle.ts(19,61): error TS2551: Property 'x' does not exist")
        rows = [(5, "frontend-vitest", "failure")]
        with mock.patch.object(SL, "fetch_job_log", return_value=(0, log)) as f:
            jobs = SL.attributed_jobs(rows, self.FILES)
        f.assert_called_once_with(5)
        self.assertEqual((jobs[0]["gap"], jobs[0]["who"]), ("", {1: ["autobot-frontend/src/utils/documentTitle.ts"]}))

    def test_a_failed_fetch_stays_a_gap(self):
        with mock.patch.object(SL, "fetch_job_log", return_value=(1, "")):
            self.assertTrue(SL.attributed_jobs([(5, "j", "failure")], self.FILES)[0]["gap"])

    def test_ansi_escaped_ts_error_is_attributed_by_path_suffix(self):
        line = f"{self.ESC}##[error]{self.RST}src/utils/documentTitle.ts(19,61): error TS2551: nope"
        gap, who, _ = self.who(self.stamped(line))
        self.assertEqual((gap, who), ("", {1: ["autobot-frontend/src/utils/documentTitle.ts"]}))

    def test_flake8_line_is_attributed_to_the_member_changing_the_file(self):
        line = "autobot-backend/api/embeddings.py:323:121: E501 line too long (130 > 120)"
        gap, who, _ = self.who(self.stamped(line))
        self.assertEqual((gap, who), ("", {2: ["autobot-backend/api/embeddings.py"]}))

    def test_guard_assertion_naming_a_file_is_attributed(self):
        log = self.stamped("=== FAILURES ===", "_ test_release_info_home _", "t_guard.py:9: in test_release_info_home",
                           "E AssertionError: #18093 x outside its canonical home: "
                           "['autobot_shared/release_info.py:111']",
                           "=== 1 failed, 4 passed in 1.00s ===")
        gap, who, _ = self.who(log)
        self.assertEqual((gap, who), ("", {3: ["autobot_shared/release_info.py"]}))

    def test_unknown_lint_path_is_unattributed_and_refuses(self):
        log = self.stamped("##[error]src/other/nobody.ts(1,2): error TS2304: Cannot find name")
        job = {"name": "vitest", "conclusion": "failure", "gap": SL.parse_job_log(log)["gap"],
               "cases": SL.attribute_cases(SL.parse_job_log(log), self.FILES), "who": {}}
        why, _, landable = SL.partial_plan([1, 2, 3, 4], self.FILES, [job])
        self.assertIn("unattributed failure: vitest", why)
        self.assertEqual(landable, [])

    def test_suffix_match_is_on_a_path_boundary(self):
        self.assertTrue(SL.path_ends_with("autobot-frontend/src/a.ts", "src/a.ts"))
        self.assertFalse(SL.path_ends_with("autobot-frontend/src/xa.ts", "a.ts"))
        self.assertFalse(SL.path_ends_with("src/a.ts", ""))

    def test_lint_beside_an_unparsed_error_or_with_exit_summary(self):
        ts = "##[error]src/utils/documentTitle.ts(19,61): error TS2551: x"
        ok = self.stamped(ts, "##[error]Process completed with exit code 1.")
        self.assertEqual(SL.parse_job_log(ok)["gap"], "")
        other = self.stamped(ts, "##[error]FAIL src/a.spec.ts > renders",
                             "##[error]Process completed with exit code 1.")
        self.assertIn("no pytest failed/error count", SL.parse_job_log(other)["gap"])

    def test_a_truncated_or_incomplete_log_with_lint_lines_is_still_a_gap(self):
        line = "src/utils/documentTitle.ts(19,61): error TS2551: x\n"
        self.assertTrue(SL.parse_job_log(line)["gap"])                                  # no job-end marker
        self.assertTrue(SL.parse_job_log(line + "The log was truncated\n" + self.END)["gap"])
        self.assertTrue(SL.parse_job_log(f"{self.ESC}{self.RST}\n")["gap"])


class UntestedMainMarker(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(SL, "STATE", Path(self.tmp.name))
        self.patch.start()
        self.pcm = mock.Mock(write_atomic=lambda p, t: Path(p).write_text(t, encoding="utf-8"))
        self.pcp = mock.patch.object(SL, "pc", return_value=self.pcm)
        self.pcp.start()

    def tearDown(self):
        self.pcp.stop(); self.patch.stop(); self.tmp.cleanup()

    def test_mark_print_and_clear_only_by_the_verifying_stack(self):
        with mock.patch("builtins.print") as pr:
            SL.mark_untested("s1")
            self.assertEqual(SL.untested_since(), "s1")
            SL.clear_untested({"id": "s2", "verifies_partial": ""})       # built before the mark: not the verifier
            self.assertEqual(SL.untested_since(), "s1")
            SL.clear_untested({"id": "s3", "verifies_partial": "s1"})
        self.assertEqual(SL.untested_since(), "")
        pr.assert_any_call("main untested since partial land of s1: next stack run is the verification")

    def test_marker_is_not_a_stack_state_file(self):
        SL.mark_untested("s1") if False else (SL.STATE / f".{SL.UNTESTED}").write_text("s1", encoding="utf-8")
        self.assertEqual(list(SL.STATE.glob("*.json")), [])


class StackSlots(unittest.TestCase):
    ST = {"id": "s1", "run_id": 5, "prs": [{"pr": 1}], "landed": [],
          "created": (SL.datetime.datetime.now() - SL.datetime.timedelta(hours=10)).isoformat()}   # past 6h, under 24h

    def test_green_but_unlanded_stack_still_holds_its_slot(self):
        with mock.patch.object(SL, "run_info", return_value=("completed", "success", "", "")), \
                mock.patch.object(SL, "pr_merged", return_value=False):
            self.assertTrue(SL.stack_in_flight(self.ST))

    def test_partial_landed_stack_holds_nothing(self):
        self.assertFalse(SL.stack_in_flight({**self.ST, "partial_landed": {"culprits": [1]}}))

    def test_unreadable_run_ages_out_with_one_warning_line(self):
        with mock.patch.object(SL, "run_info", side_effect=SystemExit(1)), mock.patch("builtins.print") as pr, \
                mock.patch.object(SL, "pr_merged", return_value=False):
            self.assertFalse(SL.stack_in_flight(self.ST))                  # created long ago: past the 6h default
            fresh = {**self.ST, "created": SL.datetime.datetime.now().isoformat()}
            self.assertTrue(SL.stack_in_flight(fresh))
        self.assertEqual(pr.call_count, 1)
        self.assertIn("not counted as in flight", pr.call_args.args[0])

    def test_unreadable_changed_files_defer_fail_closed(self):
        self.assertIn("unreadable", SL.inflight_overlap(7, None, [("s1", {1: {"a.py"}})]))
        facts = lambda n: {"headRefOid": "h" * 40}
        with mock.patch.object(SL, "pr_facts", side_effect=facts), mock.patch.object(SL, "check_pr", return_value=[]), \
                mock.patch.object(SL, "behind_by", return_value=0), \
                mock.patch.object(SL, "pr_files", return_value=None), \
                mock.patch("builtins.print") as pr:
            ok, stop = SL.plan_prs([7], 8, [], [("s1", {1: {"a.py"}})])
        self.assertEqual(ok, [])
        self.assertTrue(any(str(c.args[0]).startswith("DEFERRED #7") for c in pr.call_args_list))

    def test_chained_parent_counts_toward_the_limit(self):
        a = mock.Mock(prs=[7], build=True, plan=False, on="p", max=8)
        with mock.patch.object(SL, "inflight_stacks", return_value=[{"id": "p"}, {"id": "q"}]), \
                mock.patch.object(SL, "die", side_effect=SystemExit(1)) as die:
            with self.assertRaises(SystemExit):
                SL.dispatch_plan_build(a)
        self.assertIn("at most 2", die.call_args.args[0])


class PartialLandedRefusal(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(SL, "inflight_stacks", return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def test_land_and_split_refuse_a_partially_landed_stack(self):
        st = {"id": "s1", "partial_landed": {"culprits": [2]}, "landed": [1], "prs": []}
        with mock.patch.object(SL, "load", return_value=st):
            for fn in (SL.cmd_land, SL.cmd_split, SL.cmd_land_partial):
                with self.assertRaises(SystemExit):
                    fn("s1")

    def test_land_partial_marks_untested_retires_and_flags_the_stack(self):
        st = {"id": "s1", "base": "m", "landed": [], "branch": "stack/s1", "tip": "t",
              "prs": [{"pr": n, "head": f"h{n}", "tree": "t"} for n in (1, 2)]}
        def land(st, s, tree_check=True):
            st["landed"].append(s["pr"])
        with mock.patch.object(SL, "member_gates", return_value=[1]), mock.patch.object(SL, "freeze_heads"), \
                mock.patch.object(SL, "restore_labels", return_value=([], [])), \
                mock.patch.object(SL, "land_one", land), \
                mock.patch.object(SL, "eject_red", return_value=[]), mock.patch.object(SL, "mark_untested") as mark, \
                mock.patch.object(SL, "save"), mock.patch.object(SL, "retire_stack", return_value=[]) as retire, \
                mock.patch("builtins.print"):
            SL.land_partial(st, [2], [1], [{"name": "j"}])
        mark.assert_called_once_with("s1")
        retire.assert_called_once()
        self.assertEqual(st["partial_landed"]["culprits"], [2])


class InflightMemberRefusal(unittest.TestCase):
    def test_a_member_re_stacked_into_an_in_flight_stack_is_not_merged_by_the_old_stack(self):
        st = {"id": "old", "base": "m", "landed": [], "prs": [{"pr": 1}, {"pr": 2}]}
        newer = {"id": "new", "prs": [{"pr": 2}, {"pr": 9}]}
        with mock.patch.object(SL, "inflight_stacks", return_value=[newer, {"id": "old", "prs": [{"pr": 1}]}]), \
                mock.patch.object(SL, "member_gates") as gates, mock.patch.object(SL, "land_one") as land, \
                mock.patch.object(SL, "die", side_effect=SystemExit(1)) as die:
            with self.assertRaises(SystemExit):
                SL.land_partial(st, [], [1, 2], [{"name": "j"}])
        self.assertIn("#2 is a member of in-flight stack new", die.call_args.args[0])
        gates.assert_not_called()
        land.assert_not_called()

    def test_clash_ignores_the_stack_itself_and_unrelated_prs(self):
        st = {"id": "old"}
        with mock.patch.object(SL, "inflight_stacks", return_value=[{"id": "old", "prs": [{"pr": 1}]},
                                                                     {"id": "x", "prs": [{"pr": 5}]}]):
            self.assertEqual(SL.inflight_clash(st, [1, 2]), {})


class PartialLand(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(SL, "inflight_stacks", return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def test_lands_each_member_at_its_own_head_without_the_tree_check_and_labels_culprits(self):
        st = {"id": "s1", "base": "m", "landed": [], "branch": "stack/s1", "tip": "t",
              "prs": [{"pr": n, "head": f"h{n}", "tree": f"t{n}"} for n in (1, 2, 3)]}
        calls = []
        with mock.patch.object(SL, "inflight_stacks", return_value=[]), \
                mock.patch.object(SL, "member_gates", return_value=[1, 3]) as gates, \
                mock.patch.object(SL, "freeze_heads"), mock.patch.object(SL, "restore_labels", return_value=([], [])), \
                mock.patch.object(SL, "land_one", side_effect=lambda st, s, tree_check=True:
                                  calls.append((s["pr"], tree_check)) or st["landed"].append(s["pr"])), \
                mock.patch.object(SL, "eject_red", return_value=[]) as eject, mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "mark_untested"), mock.patch.object(SL, "retire_stack", return_value=[]), \
                mock.patch("builtins.print"):
            rc = SL.land_partial(st, [2], [1, 3], [{"name": "j"}])
        self.assertEqual(calls, [(1, False), (3, False)])
        self.assertEqual(gates.call_args.args[1], {1, 3})
        self.assertFalse(gates.call_args.kwargs["reconcile"])
        self.assertEqual(eject.call_args.args[1]["pr"], 2)
        self.assertEqual(rc, 0)

    def test_a_refused_member_stops_the_landing_and_ejects_nobody(self):
        st = {"id": "s1", "base": "m", "landed": [], "prs": [{"pr": n, "head": f"h{n}", "tree": "t"} for n in (1, 2)]}
        with mock.patch.object(SL, "member_gates", return_value=[1]), mock.patch.object(SL, "freeze_heads"), \
                mock.patch.object(SL, "restore_labels", return_value=([1], [])), \
                mock.patch.object(SL, "land_one", return_value="#1 refused by gate main-moved"), \
                mock.patch.object(SL, "eject_red") as eject, mock.patch("builtins.print"):
            rc = SL.land_partial(st, [2], [1], [{"name": "j"}])
        self.assertEqual(rc, 1)
        eject.assert_not_called()

    def test_flag_requires_land_and_help_documents_the_risk(self):
        self.assertIn("NOT the tested tree", SL.PARTIAL_HELP)


if __name__ == "__main__":
    unittest.main()
