"""stack-land --build never re-dispatches a red stack (#242): a build whose {pr: head} set equals that of a red stack
(retired or not) is refused naming the earlier stack, and a masked-coverage refusal whose ROOT-gate failures are all
attributed to one member still records that member as a culprit at its head (the #228 exclusion then applies)."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, json, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_identical_red", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_identical_red", loader))
loader.exec_module(SL)
H = {62: "a" * 40, 262: "b" * 40, 265: "c" * 40}
MASKED = (f"run coverage: {SL.MASKED_COVERAGE} downstream of run-precommit, short-check: skipped python-shard "
          "(their results are unknown)")


def stack(sid, heads=None, **kw):
    heads = H if heads is None else heads
    return {"id": sid, "prs": [{"pr": n, "head": h} for n, h in heads.items()], "landed": [], **kw}


def case(who=()):
    return {"name": "c", "who": {n: ["f"] for n in who}, "slug": {}}


def job(cases, root=True, concl="failure"):
    who = {n: fl for c in cases for n, fl in c["who"].items()}
    return {"name": "j", "conclusion": concl, "who": who, "gap": "", "cases": cases, "failed_root": root}


RED = ["completed", "failure", "x", "u"]
BASE, OTHER = "1" * 40, "2" * 40


class IdenticalRed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.run = {"s1": RED}
        for p in (mock.patch.object(SL, "STATE", self.d), mock.patch.object(SL, "run_info", side_effect=self.info)):
            p.start()
            self.addCleanup(p.stop)
        SL.REBUILD_RED[0] = False
        SL.IDENTICAL_REPORTED.clear()
        self.addCleanup(lambda: SL.REBUILD_RED.__setitem__(0, False))

    def info(self, st):
        if isinstance(self.run.get(st["id"]), SystemExit):
            raise self.run[st["id"]]
        return self.run.get(st["id"], ["completed", "success", "x", "u"])

    def put(self, st):
        st = {"run_id": 5, "base": BASE, **st}
        (self.d / f"{st['id']}.json").write_text(json.dumps(st), encoding="utf-8")

    def refused(self, heads=None, base=BASE):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            SL.refuse_identical_red(dict(H if heads is None else heads), base)
        return err.getvalue()

    def test_a_build_equal_to_a_red_stack_is_refused_and_names_it(self):
        self.put(stack("s1", retired={"reason": "run concluded failure", "done": True}))
        msg = self.refused()
        self.assertIn("build refused: stack s1 ran the same members at the same heads", msg)
        self.assertIn("run concluded failure", msg)
        self.assertIn("--rebuild-red", msg)

    def test_a_rerun_flag_does_not_make_a_stack_red_its_final_conclusion_does(self):         # F1
        self.put(stack("s1", rerun=True, partial_verdict={"verdict": "refused"}, bisect={"red": 1}))
        self.run["s1"] = ["completed", "success", "x", "u"]                  # re-run, then green
        SL.refuse_identical_red(dict(H), BASE)

    def test_only_a_plain_failure_is_red_infrastructure_conclusions_are_a_new_build(self):   # F2
        for concl in ("timed_out", "startup_failure", "cancelled", "skipped"):
            self.put(stack("s1", retired={"reason": f"run concluded {concl}"}))
            self.run["s1"] = ["completed", concl, "x", "u"]
            SL.refuse_identical_red(dict(H), BASE)
        self.run["s1"] = SystemExit(1)                                       # run unreadable: the record decides
        for reason, red in (("run concluded timed_out", False), ("run concluded startup_failure", False),
                            ("run concluded failure", True)):
            self.put(stack("s1", retired={"reason": reason}))
            self.assertEqual(SL.red_stack_reason(json.loads((self.d / "s1.json").read_text())) != "", red, reason)

    def test_a_pre_check_failure_never_dispatched_counts_as_red(self):                        # F9
        self.put(stack("s1", run_id=None, retired={"reason": SL.PRECHECK_RETIRE_REASON}))
        self.assertIn(SL.PRECHECK_RETIRE_REASON, self.refused())
        self.put(stack("s1", run_id=None, retired={"reason": SL.METADATA_RETIRE_REASON}))
        SL.refuse_identical_red(dict(H), BASE)

    def test_the_same_heads_on_a_new_base_are_refused_unless_main_changed_the_members_scope(self):   # F3
        self.put(stack("s1", retired={"reason": "run concluded failure"}))
        files = {62: {"a.py"}, 262: {"b.py"}, 265: {"c.py"}}
        with mock.patch.object(SL, "member_files", return_value=files):
            with mock.patch.object(SL, "main_changed_files", return_value={"docs/x.md"}):
                self.assertIn("stack s1", self.refused(base=OTHER))               # main moved, not in the scope
            with mock.patch.object(SL, "main_changed_files", return_value=None):
                self.assertIn("stack s1", self.refused(base=OTHER))               # unreadable diff: fail closed
            with mock.patch.object(SL, "main_changed_files", return_value={"b.py"}):
                SL.refuse_identical_red(dict(H), OTHER)                           # a member file changed on main
            with mock.patch.object(SL, "main_changed_files") as diff:
                self.assertIn("stack s1", self.refused(base=BASE))                # same base: no diff needed
            diff.assert_not_called()

    def test_the_newest_identical_stack_decides_and_rebuild_red_is_the_explicit_override(self):   # F4
        self.put(stack("s1", retired={"reason": "run concluded failure"}))
        self.put(stack("s2"))                                                  # newer, green
        self.run.update(s1=RED, s2=["completed", "success", "x", "u"])
        SL.refuse_identical_red(dict(H), BASE)
        self.run["s2"] = RED                                                    # newer, red: it is the one named
        self.assertIn("stack s2", self.refused())
        SL.REBUILD_RED[0] = True
        with mock.patch("builtins.print") as pr:
            SL.refuse_identical_red(dict(H), BASE)
        self.assertIn("--rebuild-red: rebuilding the members of red stack s2", pr.call_args.args[0])
        SL.refuse_identical_red(dict(H), BASE)                       # reported once only
        self.assertEqual(pr.call_count, 1)

    def test_precheck_red_json_beside_the_stacks_prints_no_identical_red_warning(self):     # #287
        (self.d / "precheck-red.json").write_text(json.dumps({f"{'a' * 40}:{'m' * 40}": {"pr": 62}}),
                                                  encoding="utf-8")
        self.run["20261222-1150"] = RED                        # a real id sorts BEFORE precheck-red: it is scanned
        self.put(stack("20261222-1150", retired={"reason": "run concluded failure", "done": True}))
        msg = self.refused()                                     # the real red stack is still found and refused
        self.assertIn("stack 20261222-1150 ran the same members", msg)
        self.assertNotIn("precheck-red", msg)                    # was: "precheck-red.json: skipped … KeyError: 'prs'"

    def test_a_corrupt_stack_record_still_warns_naming_the_file(self):                       # #287
        (self.d / "s9.json").write_text('{"id": "s9", "prs": [{"pr": 62}]}', encoding="utf-8")   # no head
        (self.d / "s8.json").write_text("{not json", encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(SL.identical_red_stack(dict(H), BASE))
        self.assertIn("WARNING: s9.json: skipped by the identical-red-stack check (KeyError", err.getvalue())
        self.assertIn("WARNING: s8.json: skipped by the identical-red-stack check (JSONDecodeError", err.getvalue())

    def test_a_different_head_or_member_set_is_a_new_build(self):
        self.put(stack("s1", retired={"reason": "run concluded failure"}))
        for heads in ({**H, 62: "d" * 40}, {62: H[62], 262: H[262]}, {**H, 7: "e" * 40}):
            SL.refuse_identical_red(dict(heads), BASE)

    def test_dry_run_reports_the_refusal_without_dying(self):                                # F5
        self.put(stack("s1", retired={"reason": "run concluded failure"}))
        with mock.patch("builtins.print") as pr:
            SL.refuse_identical_red(dict(H), BASE, dry=True)
        self.assertIn("DRY-RUN: would be refused: stack s1", pr.call_args.args[0])

    def test_the_early_check_runs_after_the_pre_check_on_the_planned_heads_and_before_any_merge(self):   # N3
        calls = []
        with mock.patch.multiple(SL, plan_prs=mock.Mock(return_value=(list(H.items()), None)),
                                 prebuild_prechecks=mock.Mock(side_effect=lambda ok, *a: calls.append("pre") or ok),
                                 ensure_scratch=mock.DEFAULT, git=mock.Mock(return_value=(0, BASE, "")),
                                 refuse_identical_red=mock.Mock(side_effect=lambda *a: calls.append(a) or
                                                                (_ for _ in ()).throw(SystemExit(1))),
                                 merge_admitted=mock.DEFAULT) as m, self.assertRaises(SystemExit):
            SL.cmd_build([62], 8, False)
        self.assertEqual(calls, ["pre", (H, BASE, False)])         # the planned (pre-sync) heads, the build's base
        m["merge_admitted"].assert_not_called()

    def test_the_identical_red_note_is_printed_once_and_has_no_doubled_prefix(self):          # N6
        self.put(stack("s1", retired={"reason": "run concluded failure"}))
        with mock.patch("builtins.print") as pr:
            SL.refuse_identical_red(dict(H), BASE, dry=True)
            SL.refuse_identical_red(dict(H), BASE, dry=True)
        self.assertEqual(pr.call_count, 1)
        self.assertEqual(pr.call_args.args[0][:46], "DRY-RUN: would be refused: stack s1 ran the sa")
        self.assertNotIn("build refused", pr.call_args.args[0])

    def test_rebuild_red_without_build_is_a_warning(self):                                    # N6
        a = mock.Mock(rebuild_red=True, build=False, plan=True, on=None, prs=[1], max=8)
        err = io.StringIO()
        with mock.patch.multiple(SL, inflight_stacks=mock.Mock(return_value=[]), red_pending_stacks=mock.Mock(
                return_value=[]), inflight_members=mock.Mock(return_value=[]), cmd_plan=mock.Mock(return_value=0)), \
                contextlib.redirect_stderr(err):
            SL.plan_build_pass(a)
        self.assertIn("--rebuild-red only applies with --build", err.getvalue())

    def test_an_inconclusive_newer_stack_does_not_clear_an_older_red_one(self):               # N2
        self.put(stack("s1", retired={"reason": "run concluded failure"}))
        self.put(stack("s2"))
        for newer in (["completed", "cancelled", "x", "u"], ["in_progress", "", "x", "u"],
                      ["completed", "timed_out", "x", "u"], SystemExit(1)):
            self.run.update(s1=RED, s2=newer)
            self.assertIn("stack s1", self.refused(), newer)
        self.run["s2"] = ["completed", "success", "x", "u"]                                 # definitely green: clears
        SL.refuse_identical_red(dict(H), BASE)

    def test_an_unreadable_run_names_the_recorded_reason_only_when_it_is_the_red_one(self):   # N11
        self.run["s1"] = SystemExit(1)
        both = stack("s1", retired={"reason": "superseded"}, partial_verdict={"verdict": "refused"})
        self.assertEqual(SL.stack_outcome({**both, "run_id": 5}), ("red", "partial verdict recorded"))
        failure = {**both, "retired": {"reason": "run concluded failure"}}
        self.assertEqual(SL.stack_outcome({**failure, "run_id": 5}), ("red", "run concluded failure"))

    def test_the_reported_set_is_cleared_for_each_planning_pass(self):                         # N12
        SL.IDENTICAL_REPORTED.add("s1")
        a = mock.Mock(rebuild_red=False, build=False, plan=True, on=None, prs=[1], max=8)
        with mock.patch.multiple(SL, inflight_stacks=mock.Mock(return_value=[]), red_pending_stacks=mock.Mock(
                return_value=[]), inflight_members=mock.Mock(return_value=[]), cmd_plan=mock.Mock(return_value=0)):
            SL.plan_build_pass(a)
        self.assertEqual(SL.IDENTICAL_REPORTED, set())

    def test_a_scope_that_cannot_be_read_stays_refused_whatever_error_it_raises(self):       # N4
        self.put(stack("s1", retired={"reason": "run concluded failure"}))
        for err in (SystemExit(1), OSError("boom"), ValueError("x"), KeyError("k"), TypeError("t"),
                    SL.subprocess.TimeoutExpired("git", 1)):
            with mock.patch.object(SL, "main_changed_files", return_value={"a.py"}), \
                    mock.patch.object(SL, "member_files", side_effect=err):
                self.assertIn("stack s1", self.refused(base=OTHER), err)
            with mock.patch.object(SL, "main_changed_files", side_effect=err):
                self.assertIn("stack s1", self.refused(base=OTHER), err)

    def test_an_unreadable_or_odd_state_file_is_skipped_with_one_warning_line(self):         # F10
        (self.d / "bad.json").write_text("not json", encoding="utf-8")
        (self.d / "odd.json").write_text(json.dumps({"id": "odd", "prs": [1]}), encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(SL.identical_red_stack(dict(H), BASE))
        self.assertEqual(sorted(l.split(":")[0] for l in err.getvalue().splitlines()),
                         ["WARNING", "WARNING"])
        self.assertIn("bad.json", err.getvalue())

    def test_finish_build_refuses_before_pushing_or_dispatching(self):
        self.put(stack("s1", retired={"reason": "run concluded failure"}))
        with mock.patch.object(SL, "git") as git, mock.patch.object(SL, "dispatch_stack") as dispatch, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            SL.finish_build(stack("s2", base=BASE, tip="t", branch="stack/s2"), False)
        git.assert_not_called()
        dispatch.assert_not_called()


class MaskedRoot(unittest.TestCase):
    def test_a_masked_refusal_with_every_root_failure_owned_names_the_sole_culprit(self):
        self.assertEqual(SL.sole_culprits(MASKED, [job([case([62])]), job([case([62])])]), [62])
        self.assertEqual(SL.sole_culprits(MASKED, [job([case([62]), case([262])])]), [62, 262])

    def test_it_records_nothing_when_a_failing_job_is_not_a_failed_root_or_a_case_is_unowned(self):
        self.assertEqual(SL.sole_culprits(MASKED, [job([case([62])], root=False)]), [])
        self.assertEqual(SL.sole_culprits(MASKED, [job([case([62])]), job([case()])]), [])
        self.assertEqual(SL.sole_culprits(MASKED, []), [])
        self.assertEqual(SL.sole_culprits(MASKED, [job([case([62])], concl="cancelled")]), [])
        self.assertEqual(SL.sole_culprits(MASKED, [job([case([62, 262])])]), [])              # co-owned case

    def test_any_other_refusal_still_records_nothing(self):
        for why in ("run coverage: must-run job `python-shard` is absent from the run", "unattributed failure: j"):
            self.assertEqual(SL.sole_culprits(why, [job([case([62])])]), [], why)

    def test_the_roots_are_derived_from_the_graph_not_from_a_list_of_gate_names(self):        # F7, F8
        graph = {"short-check": {"name": "short-check", "needs": []},
                 "run-precommit": {"name": "run-precommit / Pre-commit Configuration", "needs": []},
                 "python-shard": {"name": "python-shard (${{ matrix.n }})", "needs": ["short-check"]},
                 "tests": {"name": "tests", "needs": ["python-shard"]}}
        rows = [("1", "short-check", "failure"), ("2", "run-precommit / Pre-commit Configuration", "failure"),
                ("3", "python-shard (3)", "failure"), ("4", "tests", "skipped")]
        self.assertEqual(SL.failed_roots(rows, graph), {"short-check", "run-precommit"})
        names = ["short-check", "run-precommit / Pre-commit Configuration", "python-shard (3)", "unrelated-job"]
        jobs = [{"name": n, "conclusion": "failure", "who": {62: ["f"]}, "gap": "", "cases": []} for n in names]
        with mock.patch.multiple(SL, ensure_scratch=mock.DEFAULT, member_files=mock.Mock(return_value={62: {"f"}}),
                                 run_jobs=mock.Mock(return_value=rows), stack_graph=mock.Mock(return_value=graph),
                                 tip_files=mock.Mock(return_value=set()), attributed_jobs=mock.Mock(return_value=jobs),
                                 member_churn=mock.Mock(return_value=[])):
            out = SL.attribute_red_stack(stack("s1", {62: H[62]}))
        self.assertEqual([j["failed_root"] for j in out[4]], [True, True, False, False])   # wildcard, unrelated

    def test_downstream_aggregate_failures_are_dropped_so_they_never_defeat_masked_root_ok(self):   # N5
        graph = {"short-check": {"name": "short-check", "needs": []},
                 "tests": {"name": "tests", "needs": ["short-check"]}}
        rows = [("1", "short-check", "failure"), ("2", "tests", "failure")]
        self.assertEqual(SL.downstream_failures(rows, graph), {"tests"})
        with mock.patch.object(SL, "fetch_job_log", return_value=(1, "")) as fetch:
            jobs = SL.attributed_jobs(rows, {62: {"f"}}, graph, set())
        self.assertEqual([j["name"] for j in jobs], ["short-check"])
        fetch.assert_called_once_with("1")

    def test_coverage_problem_emits_the_prefix_masked_root_ok_reads(self):                    # F6
        graph = {"short-check": {"name": "short-check", "needs": []},
                 "build": {"name": "build", "needs": ["short-check"]}, "tests": {"name": "tests", "needs": ["build"]}}
        rows = [("1", "short-check", "failure"), ("2", "build", "skipped"), ("3", "tests", "skipped")]
        cov = SL.coverage_problem(rows, graph)
        self.assertTrue(cov.startswith(SL.MASKED_COVERAGE), cov)
        why = SL.partial_plan([62], {62: {"f"}}, [job([case([62])])], coverage=cov)[0]
        self.assertTrue(SL.masked_root_ok(why, [job([case([62])])]), why)
        self.assertEqual(SL.sole_culprits(why, [job([case([62])])]), [62])

    def test_cmd_land_partial_records_the_culprit_of_a_masked_refusal_and_still_refuses(self):
        recorded = []
        plan = (MASKED, [], [], {62: ["f"]}, [job([case([62])])])
        with mock.patch.multiple(SL, load=mock.Mock(return_value=stack("s1")),
                                 untested_since=mock.Mock(return_value=""),
                                 split_gate=mock.Mock(return_value=None), refuse_partial_landed=mock.DEFAULT,
                                 attribute_red_stack=mock.Mock(return_value=plan), save=mock.DEFAULT,
                                 record_culprits=mock.Mock(side_effect=lambda st, sole, *a: recorded.append(sole))), \
                contextlib.redirect_stderr(io.StringIO()), mock.patch("builtins.print"), self.assertRaises(SystemExit):
            SL.cmd_land_partial("s1")
        self.assertEqual(recorded, [[62]])


if __name__ == "__main__":
    unittest.main()
