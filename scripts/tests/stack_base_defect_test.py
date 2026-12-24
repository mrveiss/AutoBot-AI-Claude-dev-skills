"""stack-land treats a failure NO member is attributed for, seen on two ADJACENT stacks, as a base defect (#300):
--build then builds only a fix stack (PRs declaring `Fixes-base-defect: <id>` and touching a file the failure names);
one record serves a signature; a green job in a newer completed stack run (ci.yml or satellite), or a reasoned human
clear, closes it. A red job of any kind refuses the land (red CI never merges)."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, json, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_base_defect", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_base_defect", loader))
loader.exec_module(SL)
TEST_ID = "tests/test_x.py::test_a"
SIG = f"unit-gate :: {TEST_ID}"


def stack(sid, prs, run_id, created):
    return {"id": sid, "prs": [{"pr": n, "head": f"h{n}"} for n in prs], "run_id": run_id, "created": created,
            "tip": "tip" + sid, "landed": []}


def job(case=TEST_ID, name="unit-gate", who=None):
    c = {"name": case, "who": {n: ["f.py"] for n in who or ()}, "slug": {}}
    return {"name": name, "conclusion": "failure", "who": dict(c["who"]), "gap": "", "cases": [c]}


class FakePC:
    def write_atomic(self, path, text):
        Path(path).write_text(text, encoding="utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        _sandbox.fake_ledger(self, SL)
        for p in (mock.patch.object(SL, "STATE", self.d), mock.patch.object(SL, "pc", lambda: FakePC()),
                  mock.patch.object(SL, "ensure_scratch", lambda: None),
                  mock.patch.object(SL, "member_files", lambda st: {}),
                  mock.patch.object(SL, "stack_graph", lambda st: None),
                  mock.patch.object(SL, "tip_files", lambda st: set()),
                  mock.patch.object(SL, "tip_defines", lambda st, f: None)):
            p.start()
            self.addCleanup(p.stop)

    def observe(self, sid, prs, run_id, created, jobs=(), concl="failure", green=(), attempt="1"):
        """Save stack `sid` and observe its completed run: `jobs` fail, jobs named in `green` succeed."""
        st = stack(sid, prs, run_id, created)
        SL.save(st)
        rows = [(i, j["name"], "failure") for i, j in enumerate(jobs)] + [(90 + i, n, "success")
                                                                          for i, n in enumerate(green)]
        with mock.patch.object(SL, "observed_rows", lambda s: rows), \
                mock.patch.object(SL, "attributed_jobs", lambda *a, **k: list(jobs)), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            SL.observe_run(st, concl, attempt)
        self.out = buf.getvalue()

    def records(self):
        return SL.base_defect_records()

    def two_stacks(self):
        self.observe("s1", [1, 2], 111, "1", [job()])
        self.observe("s2", [2, 3], 222, "2", [job()])
        return self.records()[0][0].name.removeprefix(".base-defect-")


class Recurrence(Base):
    def test_unattributed_failure_on_two_adjacent_stacks_opens_one_record(self):
        self.two_stacks()
        self.assertEqual([r["signature"] for _, r in self.records()], [SIG])

    def test_one_record_per_signature_reused_on_recurrence(self):
        self.two_stacks()
        self.observe("s3", [3], 333, "3", [job()])
        recs = self.records()
        self.assertEqual(len(recs), 1)
        self.assertEqual([r["run_id"] for r in recs[0][1]["runs"]], [111, 222, 333])

    def test_a_shared_member_who_is_the_culprit_opens_no_record(self):
        self.observe("s1", [1, 2], 111, "1", [job(who=[2])])
        self.observe("s2", [2, 3], 222, "2", [job(who=[2])])
        self.assertEqual(self.records(), [])

    def test_an_attributed_culprit_on_either_stack_opens_no_record(self):
        self.observe("s1", [1, 2], 111, "1", [job()])
        self.observe("s2", [3, 4], 222, "2", [job(who=[3])])
        self.assertEqual(self.records(), [])

    def test_red_green_red_is_not_a_recurrence(self):
        self.observe("s1", [1], 111, "1", [job()])
        self.observe("s2", [2], 222, "2", [], concl="success", green=["unit-gate"])
        self.observe("s3", [3], 333, "3", [job()])
        self.assertEqual(self.records(), [])

    def test_an_unobserved_stack_in_between_breaks_adjacency(self):
        self.observe("s1", [1], 111, "1", [job()])
        SL.save(stack("s2", [2], 222, "2"))
        self.observe("s3", [3], 333, "3", [job()])
        self.assertEqual(self.records(), [])

    def test_a_flaky_red_that_a_rerun_turned_green_is_no_recurrence(self):
        self.observe("s1", [1], 111, "1", [job()], attempt="1")
        self.observe("s1", [1], 111, "1", [], concl="success", green=["unit-gate"], attempt="2")
        self.assertEqual(SL.read_obs("s1")["attempt"], "2")
        self.observe("s2", [2], 222, "2", [job()])
        self.assertEqual(self.records(), [])

    def test_a_rerun_that_stays_red_keeps_the_observation_without_double_counting(self):
        self.observe("s1", [1], 111, "1", [job()], attempt="1")
        self.observe("s1", [1], 111, "1", [job()], attempt="2")
        self.assertEqual(SL.read_obs("s1")["sigs"], [SIG])
        self.observe("s2", [2], 222, "2", [job()])
        recs = self.records()
        self.assertEqual(len(recs), 1)
        self.assertEqual([r["run_id"] for r in recs[0][1]["runs"]], [111, 222])

    def test_a_green_rerun_of_the_stack_that_opened_the_record_clears_it(self):
        self.two_stacks()
        self.observe("s2", [2, 3], 222, "2", [], concl="success", green=["unit-gate"], attempt="2")
        self.assertEqual(self.records(), [])

    def test_a_signature_naming_a_file_opens_and_a_later_green_run_clears_it(self):
        err = job(name="imports", case="importerror: cannot import name 'cfg' from 'pkg/mod.py'")
        self.observe("s1", [1], 111, "1", [err])
        self.observe("s2", [2], 222, "2", [err])
        self.assertEqual(len(self.records()), 1)
        self.observe("s3", [3], 333, "3", [], concl="success", green=["imports"])
        self.assertEqual(self.records(), [])

    def test_a_different_failure_is_no_recurrence(self):
        self.observe("s1", [1], 111, "1", [job("tests/test_x.py::test_a")])
        self.observe("s2", [2], 222, "2", [job("tests/test_y.py::test_b")])
        self.assertEqual(self.records(), [])

    def test_first_error_line_skips_generic_lines_and_prefers_the_exception(self):
        log = ("2026-12-21T20:00:01.1Z ##[error]Process completed with exit code 1.\n"
               "2026-12-21T20:00:02.1Z npm warn deprecated x\n"
               "2026-12-21T20:00:03.1Z ImportError: cannot import name 'cfg' at 0x7f12ab34cd\n")
        err = SL.first_error_line(log)
        self.assertEqual(err, "importerror: cannot import name 'cfg' at H")
        self.assertEqual(SL.first_error_line("##[error]Process completed with exit code 2.\n"), "")
        j = {"name": "imports", "conclusion": "failure", "cases": [], "first_error": err, "who": {}}
        self.assertEqual(SL.failure_signatures([j]), [f"imports :: {err}"])


def shard(name, case, who=None):
    return job(case=case, name=name, who=who)


class AggBase(Base):
    """#329: replay runs 51110891265 (stack 1832) and 51111878290 (stack 1837) from the shapes observe_run parses: the
    aggregate `coverage-report` fails (`digest-mismatch: error`, no test id) beside its failing shard."""
    AGG = {"name": "coverage-report", "conclusion": "failure", "who": {}, "gap": "", "cases": [],
           "first_error": "digest-mismatch: error"}
    SHARD_CAUSE = "tests/parse_cache_test.py::test_no_new_direct_parse"
    MAIN_CAUSE = "scripts/route_order_scope.py::unconnected_code_gate"

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(SL, "AGGREGATE_JOBS", frozenset({"coverage-report", "python-suite"}))
        patch.start()
        self.addCleanup(patch.stop)


class AggregateJobs(AggBase):
    def replay(self):
        s1832 = [self.AGG, shard("python-shard", self.SHARD_CAUSE, who=[23608])]
        s1837 = [self.AGG, shard("python-shard", self.MAIN_CAUSE)]
        self.observe("1832", [23608], 51110891265, "1", s1832)
        self.observe("1837", [23609], 51111878290, "2", s1837)
        self.observe("1838", [23610], 51111878291, "3", s1837)

    def test_an_aggregate_is_never_its_own_signature_and_the_shard_cause_is_attributed(self):
        self.replay()
        self.assertEqual(SL.read_obs("1832")["sigs"], [])
        self.assertEqual(SL.read_obs("1837")["sigs"], [f"python-shard :: {SL.normalise_signature(self.MAIN_CAUSE)}"])
        self.assertEqual([r["signature"] for _, r in self.records()],
                         [f"python-shard :: {SL.normalise_signature(self.MAIN_CAUSE)}"])

    def test_the_aggregate_signature_is_refused_even_when_an_old_observation_holds_it(self):
        sig = "coverage-report :: digest-mismatch: error"
        for sid, created in (("a1", "1"), ("a2", "2")):
            st = stack(sid, [1], int(created), created)
            SL.save(st)
            SL.pc().write_atomic(self.d / SL.BASE_OBS_FILE.format(sid), json.dumps(
                {"id": sid, "created": created, "run_id": 1, "green": [], "sigs": [sig]}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            SL.note_recurrence(stack("a2", [1], 2, "2"), SL.read_obs("a2"))
        self.assertEqual(self.records(), [])
        self.assertIn("`coverage-report`", out.getvalue())
        self.assertIn("aggregate job", out.getvalue())

    def test_a_signature_with_no_file_is_never_recorded_and_the_job_is_named(self):
        err = job(name="imports", case="importerror: cannot import name 'cfg'")
        self.observe("s1", [1], 111, "1", [err])
        out = io.StringIO()
        self.observe("s2", [2], 222, "2", [err])
        with contextlib.redirect_stdout(out):
            SL.note_recurrence(stack("s2", [2], 222, "2"), SL.read_obs("s2"))
        self.assertEqual(self.records(), [])
        self.assertIn("unattributed failure in job `imports`", out.getvalue())

    def test_existing_aggregate_records_are_proposed_for_clearing_never_deleted(self):
        sig = "coverage-report :: digest-mismatch: error"
        path = SL.base_defect_path(sig)
        SL.pc().write_atomic(path, json.dumps({"signature": sig, "runs": [{"stack": "1832", "run_id": 51110891265}],
                                               "since": "1", "since_id": "1832"}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(SL.admit_fix_only([5]), [5])
        self.assertTrue(path.exists())
        self.assertIn(f"stack-land --clear-base-defect {path.name.removeprefix('.base-defect-')}", out.getvalue())
        self.assertIn("clearable record", out.getvalue())

    def write_record(self, sig):
        path = SL.base_defect_path(sig)
        SL.pc().write_atomic(path, json.dumps({"signature": sig, "runs": [{"stack": "s1", "run_id": 1}],
                                               "since": "1", "since_id": "s1"}))
        return path

    def test_an_old_file_less_record_of_a_plain_job_no_longer_blocks_and_is_listed(self):
        path = self.write_record("imports :: importerror: cannot import name 'cfg'")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(SL, "declared_fixes", lambda prs: {n: set() for n in prs}), \
                mock.patch.object(SL, "pr_files_lower", lambda n: set()):
            try:
                got = SL.admit_fix_only([5])
            except SystemExit:
                got = "build refused"
        self.assertEqual(got, [5])
        self.assertTrue(path.exists())
        self.assertIn(f"stack-land --clear-base-defect {path.name.removeprefix('.base-defect-')}", out.getvalue())
        self.assertIn("names no file", out.getvalue())

    def test_a_record_that_names_a_file_still_blocks(self):
        self.write_record(SIG)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit), \
                mock.patch.object(SL, "declared_fixes", lambda prs: {n: set() for n in prs}), \
                mock.patch.object(SL, "pr_files_lower", lambda n: set()):
            SL.admit_fix_only([5])


class UnattributedSignal(AggBase):
    """#329 review: what a base defect cannot hold is a durable signal on the stack's observation, refused at land."""
    FILE_LESS = job(name="imports", case="importerror: cannot import name 'cfg'")

    def land_partial(self, sid, concl="failure", attempt="1", jobs=(), green=()):
        """cmd_land_partial with the run read through a faked gh (completed, `concl`, `attempt`): True when it got past
        the refusals to the split gate (not refused); a refusal raises SystemExit."""
        rows = [(i, j["name"], "failure") for i, j in enumerate(jobs)] + [(90 + i, n, "success") for i, n in enumerate(green)]
        reached = type("Reached", (Exception,), {})

        def gate(*a):
            raise reached()
        gh = lambda path, *a, **k: (0, f"completed\t{concl}\tsha\turl\t{attempt}", "")
        with mock.patch.object(SL, "gh_api", gh), mock.patch.object(SL, "observed_rows", lambda s: rows), \
                mock.patch.object(SL, "attributed_jobs", lambda *a, **k: list(jobs)), \
                mock.patch.object(SL, "untested_since", lambda: None), mock.patch.object(SL, "split_gate", gate), \
                contextlib.redirect_stdout(io.StringIO()):
            try:
                SL.cmd_land_partial(sid)
            except reached:
                return True
        return False

    def test_the_first_partial_land_of_an_unread_stack_refuses_on_the_signal(self):
        SL.save(stack("s1", [1], 111, "1"))
        self.assertIsNone(SL.read_obs("s1"))
        with self.assertRaises(SystemExit):
            self.land_partial("s1", jobs=[self.FILE_LESS])
        self.assertIn("imports", SL.load("s1")["partial_verdict"]["why"])

    def test_a_green_rerun_attempt_replaces_the_observation_so_the_stale_signal_no_longer_refuses(self):
        self.observe("s1", [1], 111, "1", [self.FILE_LESS])
        with self.assertRaises(SystemExit):
            self.land_partial("s1", jobs=[self.FILE_LESS])
        self.assertTrue(self.land_partial("s1", concl="success", attempt="2", green=["imports"]))
        self.assertEqual(SL.read_obs("s1")["attempt"], "2")

    def test_a_file_less_failure_is_recorded_on_the_first_hit_and_refuses_the_partial_land_until_green(self):
        self.observe("s1", [1], 111, "1", [self.FILE_LESS])
        got = SL.read_obs("s1")["unattributed"]
        self.assertEqual([(u["job"], u["run_id"]) for u in got], [("imports", 111)])
        self.assertEqual(self.records(), [])
        with self.assertRaises(SystemExit):
            self.land_partial("s1")
        why = SL.load("s1")["partial_verdict"]["why"]
        self.assertIn("imports", why)
        self.assertIn("run 111", why)
        self.observe("s1", [1], 111, "1", [], concl="success", green=["imports"], attempt="2")
        self.assertEqual(SL.read_obs("s1")["unattributed"], [])
        self.assertTrue(self.land_partial("s1", concl="success", attempt="2", green=["imports"]))

    def test_a_red_aggregate_with_only_green_shards_is_an_unattributed_failure_that_refuses_the_land(self):
        self.observe("s1", [1], 111, "1", [self.AGG], green=["python-shard"])
        text = self.out
        self.assertIn("unattributed aggregate failure", text)
        self.assertIn("coverage-report", text)
        self.assertEqual([u["job"] for u in SL.read_obs("s1")["unattributed"]], ["coverage-report"])
        with self.assertRaises(SystemExit):
            self.land_partial("s1")
        self.assertIn("coverage-report", SL.load("s1")["partial_verdict"]["why"])

    def test_a_red_aggregate_with_a_failing_shard_is_explained_by_it(self):
        self.observe("s1", [1], 111, "1", [self.AGG, shard("python-shard", self.SHARD_CAUSE, who=[1])])
        self.assertEqual(SL.read_obs("s1")["unattributed"], [])

    def test_an_empty_aggregate_env_is_the_default_with_one_warning(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(SL.aggregate_names("  , "), SL.aggregate_names(SL.DEFAULT_AGGREGATE_JOBS))
        self.assertEqual(err.getvalue().count("STACK_LAND_AGGREGATE_JOBS is empty"), 1)
        self.assertEqual(SL.aggregate_names("a, b"), frozenset({"a", "b"}))

    def test_a_reusable_workflow_prefix_is_ignored_when_matching_an_aggregate(self):
        self.assertTrue(SL.is_aggregate("caller / coverage-report"))
        self.assertTrue(SL.is_aggregate("coverage-report"))
        self.assertFalse(SL.is_aggregate("coverage-report-extra"))
        self.assertEqual(SL.failure_signatures([{**self.AGG, "name": "caller / coverage-report"}]), [])


class RealNamesReplay(AggBase):
    """The real job names through the real attribution path (attributed_jobs, parse_job_log): logs are the only input."""
    LOGS = {
        "1": "=== FAILURES ===\n___ test_no_new_direct_parse ___\ntests/parse_cache_test.py:12: in test_no_new_direct_parse\n"
             "E   AssertionError\n=== short test summary info ===\nFAILED tests/parse_cache_test.py::test_no_new_direct_parse\n"
             "=== 1 failed in 1s ===\nComplete job\n",
        "2": "=== FAILURES ===\n___ unconnected_code_gate ___\nscripts/route_order_scope.py:3: in unconnected_code_gate\n"
             "E   AssertionError\n=== short test summary info ===\nFAILED scripts/route_order_scope.py::unconnected_code_gate\n"
             "=== 1 failed in 1s ===\nComplete job\n",
        "3": "digest-mismatch: error\n##[error]Process completed with exit code 1.\nComplete job\n",
        "4": "##[error]upstream failed: python-shard ended 'failure'\nComplete job\n"}

    def run_attribution(self, rows, files):
        with mock.patch.object(SL, "fetch_job_log", lambda jid: (0, self.LOGS[jid])):
            return SL.attributed_jobs(rows, files, None, {"tests/parse_cache_test.py", "scripts/route_order_scope.py"})

    def test_the_real_names_attribute_the_member_shard_and_leave_the_main_shard_unattributed(self):
        rows = [("1", "python-suite shard 2/8", "failure"), ("2", "coverage shard 8/12", "failure"),
                ("3", "coverage-report", "failure"), ("4", "python-suite", "failure")]
        jobs = self.run_attribution(rows, {23608: {"tests/parse_cache_test.py"}})
        self.assertEqual([j["name"] for j in jobs], ["python-suite shard 2/8", "coverage shard 8/12", "coverage-report"])
        self.assertEqual(jobs[0]["who"], {23608: ["tests/parse_cache_test.py"]})
        self.assertEqual(SL.failure_signatures(jobs), [f"coverage shard 8/12 :: unconnected_code_gate"])
        self.assertEqual([u["job"] for u in SL.unattributed_signals(jobs, 1)], ["coverage shard 8/12"])


class Observation(Base):
    def test_satellite_runs_are_read_for_signatures_and_clearing(self):
        sat = {"w1": {"id": 55, "status": "completed"}}
        with mock.patch.object(SL, "run_jobs", lambda st: [("1", "unit-gate", "success")]), \
                mock.patch.object(SL, "tip_satellites", lambda st: sat), \
                mock.patch.object(SL, "jobs_of_run", lambda rid: [("9", "real-torch", "failure")]):
            rows = SL.observed_rows({"id": "s", "run_id": 1})
        self.assertEqual(rows, [("1", "unit-gate", "success"), ("9", "real-torch", "failure")])

    def test_an_incomplete_satellite_run_means_no_observation(self):
        st = stack("s1", [1], 111, "1")
        sat = {"w1": {"id": 55, "status": "completed"}, "w2": {"id": 56, "status": "in_progress"}}
        with mock.patch.object(SL, "run_jobs", lambda s: [("1", "unit-gate", "failure")]), \
                mock.patch.object(SL, "tip_satellites", lambda s: sat), \
                mock.patch.object(SL, "jobs_of_run", lambda rid: []), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            SL.observe_run(st, "failure")
        self.assertIsNone(SL.read_obs("s1"))
        self.assertIn("satellite run is incomplete", err.getvalue())

    def test_the_observation_is_written_last_so_a_crash_leaves_nothing(self):
        self.observe("s1", [1], 111, "1", [job()])
        st = stack("s2", [2], 222, "2")
        SL.save(st)
        with mock.patch.object(SL, "observed_rows", lambda s: [(1, "unit-gate", "failure")]), \
                mock.patch.object(SL, "attributed_jobs", lambda *a, **k: [job()]), \
                mock.patch.object(SL, "note_recurrence", side_effect=RuntimeError("crash")), \
                self.assertRaises(RuntimeError):
            SL.observe_run(st, "failure")
        self.assertIsNone(SL.read_obs("s2"))

    def test_an_observation_is_pruned_with_its_stack_state(self):
        self.observe("s1", [1], 111, "1", [job()])
        self.observe("s2", [2], 222, "2", [job()])
        (self.d / "s1.json").unlink()
        SL.prune_base_obs()
        self.assertIsNone(SL.read_obs("s1"))
        self.assertIsNotNone(SL.read_obs("s2"))

    def test_status_documents_that_it_observes_and_may_clear(self):
        helptext = SL.build_parser().format_help()
        self.assertIn("--status may write or clear a base-defect record", " ".join(helptext.split()))
        self.assertIn("may open or clear", SL.__doc__ if SL.__doc__ else Path(PATH).read_text(encoding="utf-8")[:6000])

    def test_a_recurring_satellite_failure_opens_a_record_and_its_green_clears_it(self):
        self.observe("s1", [1], 111, "1", [job(name="real-torch", case="tests/t.py::test_t")])
        self.observe("s2", [2], 222, "2", [job(name="real-torch", case="tests/t.py::test_t")])
        self.assertEqual(len(self.records()), 1)
        self.observe("s3", [3], 333, "3", [], concl="success", green=["real-torch"])
        self.assertEqual(self.records(), [])

    def test_a_skipped_job_never_clears_and_an_older_green_run_does_not_either(self):
        self.two_stacks()
        self.assertEqual(SL.green_jobs([(1, "unit-gate", "skipped"), (2, "other", "success")]), ["other"])
        self.assertEqual(SL.green_jobs([(1, "unit-gate", "success"), (2, "unit-gate", "skipped")]), [])
        SL.clear_green_base_defects({"id": "x", "created": "3", "green": []})
        SL.clear_green_base_defects({"id": "old", "created": "1", "green": ["unit-gate"]})
        self.assertEqual(len(self.records()), 1)
        SL.clear_green_base_defects({"id": "new", "created": "3", "green": ["unit-gate"]})
        self.assertEqual(self.records(), [])

    def test_two_stacks_of_the_same_second_are_ordered_by_stack_id(self):
        """The record the newer stack opened is not cleared by a green run of the older one (>= tied on `created`)."""
        self.observe("s1", [1, 2], 111, "1", [job()])
        self.observe("s2", [2, 3], 222, "2", [job()])
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(self.records()[0][1]["since_id"], "s2")
        SL.clear_green_base_defects({"id": "s1", "created": "2", "green": ["unit-gate"]})   # same second as s2
        self.assertEqual(len(self.records()), 1)
        SL.clear_green_base_defects({"id": "s2", "created": "2", "green": ["unit-gate"]})
        self.assertEqual(self.records(), [])

    def test_same_second_stacks_are_adjacent_by_id_and_a_recurrence_opens_a_record(self):
        self.observe("s1", [1, 2], 111, "5", [job()])
        self.observe("s2", [2, 3], 222, "5", [job()])       # same `created` second, id after s1
        self.assertEqual([r["signature"] for _, r in self.records()], [SIG])
        self.assertEqual(SL.previous_stack({"id": "s2", "created": "5"})["id"], "s1")
        self.assertIsNone(SL.previous_stack({"id": "s1", "created": "5"}))

    def test_run_info_observes_a_completed_run_once_whatever_path_reads_it(self):
        st = stack("s1", [1], 111, "1")
        seen = []

        def fake(s, c, attempt):
            seen.append((c, attempt))
            (self.d / ".base-obs-s1").write_text(json.dumps({"run_id": 111, "attempt": attempt}))
        out = {"v": "completed\tfailure\ttipS1\turl\t1"}
        with mock.patch.object(SL, "gh_api", lambda *a, **k: (0, out["v"], "")), \
                mock.patch.object(SL, "observe_run", fake):
            self.assertEqual(len(SL.run_info(st)), 4)
            SL.run_info(st)
            out["v"] = "completed\tsuccess\ttipS1\turl\t2"       # a rerun: a new attempt is observed again
            SL.run_info(st)
        self.assertEqual(seen, [("failure", "1"), ("success", "2")])

    def test_run_info_ignores_an_unfinished_or_infra_run(self):
        st = stack("s1", [1], 111, "1")
        for status, concl in (("in_progress", ""), ("completed", "cancelled")):
            with mock.patch.object(SL, "gh_api", lambda *a, **k: (0, f"{status}\t{concl}\tt\tu", "")), \
                    mock.patch.object(SL, "observe_run", side_effect=AssertionError("observed")):
                SL.run_info(st)


class FixStack(Base):
    def api(self, bodies, files):
        def api(path, *extra):
            n = path.split("/pulls/")[1].split("/")[0]
            return 0, (files.get(n, "") if "/files" in path else bodies.get(n, "")), ""
        return mock.patch.object(SL, "gh_api", api)

    def refused(self, nums, bodies, files):
        with self.api(bodies, files), self.assertRaises(SystemExit) as cm, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            SL.admit_fix_only(nums)
        self.assertEqual(cm.exception.code, 1)
        return err.getvalue()

    def test_a_non_fix_candidate_set_is_refused_naming_signature_ids_and_runs(self):
        sid = self.two_stacks()
        text = self.refused([7, 8], {}, {})
        for want in (SIG, "111", "222", sid, "Fixes-base-defect: <id>", "--clear-base-defect"):
            self.assertIn(want, text)

    def test_a_fix_pr_beside_unrelated_prs_builds_only_the_fix(self):
        sid = self.two_stacks()
        with self.api({"8": f"Fixes-base-defect: {sid}\n"}, {"8": "tests/test_x.py\nREADME.md"}), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(SL.admit_fix_only([7, 8, 9]), [8])
        self.assertIn("not building ['#7', '#9']", out.getvalue())

    def test_a_fix_pr_whose_changed_path_has_capitals_still_matches_the_lower_cased_failure(self):
        """A recorded signature is lower-cased (normalise_signature), so the matcher reads the PR's files through
        pr_files_lower; the overlap check's pr_files keeps GitHub's case (#363)."""
        sid = self.two_stacks()
        with self.api({"8": f"Fixes-base-defect: {sid}\n"}, {"8": "Tests/Test_X.py"}), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(SL.admit_fix_only([8]), [8])

    def test_a_declaration_that_touches_no_file_the_failure_names_is_refused(self):
        sid = self.two_stacks()
        text = self.refused([8], {"8": f"Fixes-base-defect: {sid}"}, {"8": "docs/readme.md"})
        self.assertIn("changes no file its failure names (tests/test_x.py)", text)

    def test_a_declaration_for_another_id_or_inside_a_fence_does_not_admit(self):
        sid = self.two_stacks()
        self.refused([8], {"8": "Fixes-base-defect: 000000000000"}, {"8": "tests/test_x.py"})
        fenced = f"```\nFixes-base-defect: {sid}\n```\n"
        self.refused([8], {"8": fenced}, {"8": "tests/test_x.py"})

    def test_every_refusal_names_the_manual_clear_as_the_way_out(self):
        sid = self.two_stacks()
        way = "stack-land --clear-base-defect <id> --reason TEXT"
        self.assertIn(way, self.refused([8], {}, {}))
        self.assertIn(way, self.refused([8], {"8": f"Fixes-base-defect: {sid}"}, {"8": "docs/readme.md"}))
        out = io.StringIO()
        with self.api({}, {}), contextlib.redirect_stdout(out):
            SL.admit_fix_only([8], dry=True)
        self.assertIn(way, out.getvalue())

    def test_no_record_leaves_the_candidates_alone(self):
        self.assertEqual(SL.admit_fix_only([7, 8]), [7, 8])

    def test_the_refusal_comes_before_any_planning_or_pre_check(self):
        with mock.patch.object(SL, "admit_fix_only", side_effect=SystemExit(1)), \
                mock.patch.object(SL, "plan_prs", side_effect=AssertionError("planned")), \
                self.assertRaises(SystemExit):
            SL.cmd_build([7], 8, False)


class ManualClear(Base):
    def test_manual_clear_refuses_without_a_reason(self):
        sid = self.two_stacks()
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            SL.cmd_clear_base_defect(sid, "  ")
        self.assertEqual(len(self.records()), 1)

    def test_manual_clear_logs_who_when_and_why(self):
        sid = self.two_stacks()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(SL.getpass, "getuser", lambda: "alice"):
            self.assertEqual(SL.cmd_clear_base_defect(sid, "fixed on main by hand"), 0)
        self.assertEqual(self.records(), [])
        self.assertRegex(out.getvalue(), r"cleared by alice at \d{4}-\d\d-\d\dT[\d:]+Z: fixed on main by hand")

    def test_no_script_or_function_but_the_cli_calls_the_clear(self):
        scripts = Path(PATH).parent
        hits = [(f.name, i) for f in scripts.iterdir() if f.is_file() and f.suffix in ("", ".py", ".sh")
                for i, l in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1)
                if "cmd_clear_base_defect(" in l or "clear-base-defect" in l]
        self.assertEqual([h for h in hits if h[0] != "stack-land"], [], "an automated path must not clear")
        src = Path(PATH).read_text(encoding="utf-8")
        self.assertEqual(src.count("cmd_clear_base_defect("), 2)    # its definition and the one CLI dispatch


class RedRefusesLand(unittest.TestCase):
    def land(self, concl):
        st = {"id": "s1", "tip": "t" * 40, "run_id": 7, "prs": []}
        with mock.patch.object(SL, "run_info", lambda s: ("completed", concl, st["tip"], "")), \
                mock.patch.object(SL, "context_problems", lambda head: []), \
                mock.patch.object(SL, "member_gates", lambda s, green=False: []), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                return SL.land_preconditions(st), err.getvalue()
            except SystemExit:
                return None, err.getvalue()

    def test_a_red_job_of_any_kind_refuses_the_land_even_when_required_checks_are_green(self):
        got, err = self.land("failure")
        self.assertIsNone(got)
        self.assertIn("run is completed/failure", err)

    def test_a_green_run_lands(self):
        self.assertEqual(self.land("success")[0], [])


if __name__ == "__main__":
    unittest.main()
