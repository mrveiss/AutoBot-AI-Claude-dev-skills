"""A concluded red stack keeps its members deferred until `--land --partial` reached a final verdict (#230): the build
neither re-admits them nor supersedes the stack; landed, refused and ejected verdicts are recorded in the stack state
and a refused partial land releases the members. The rc=2 re-run-once path is untouched."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, json, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_pending", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_pending", loader))
loader.exec_module(SL)
RED = ("completed", "failure")


def red(**kw):
    return {"id": "s1", "run_id": 5, "landed": [], "created": SL.datetime.datetime.now().isoformat(),
            "prs": [{"pr": 7, "head": "h7"}, {"pr": 8, "head": "h8"}], **kw}


class Pending(unittest.TestCase):
    def test_a_concluded_red_stack_with_no_verdict_is_pending(self):
        with mock.patch.object(SL, "run_info", return_value=("completed", "failure", "", "")):
            self.assertTrue(SL.partial_pending(red()))

    def test_a_final_verdict_a_green_or_unconcluded_run_and_a_partial_landed_stack_are_not(self):
        for st, run in ((red(partial_verdict={"verdict": "refused"}), RED), (red(), ("completed", "success")),
                        (red(), ("in_progress", "")), (red(partial_landed={"culprits": [8]}), RED),
                        (red(retired={"done": True}), RED), (red(bisect={"probes": {}}), RED), (red(landed=[7]), RED),
                        (red(run_id=None), RED)):
            self.assertFalse(SL.partial_pending(st, run), st)

    def test_an_unreadable_run_is_pending_until_the_age_cap(self):
        with mock.patch.object(SL, "run_info", side_effect=SystemExit(1)):
            self.assertTrue(SL.partial_pending(red()))
            old = SL.datetime.datetime.now() - SL.datetime.timedelta(hours=SL.INFLIGHT_MAX_AGE_HOURS + 1)
            self.assertFalse(SL.partial_pending(red(created=old.isoformat())))

    def test_a_missing_or_unparseable_created_is_aged_so_it_is_never_pending_forever(self):
        for created in (None, "not a date"):
            st = red()
            st.pop("created")
            if created:
                st["created"] = created
            self.assertFalse(SL.partial_pending(st, RED), created)

    def test_the_members_of_a_pending_stack_are_deferred_with_the_partial_land_reason(self):
        why = SL.overlap_reason(7, {"a.py"}, [("s1", SL.RedPending({7: {"a.py"}, 8: {"b.py"}}))])
        self.assertEqual(why, "member of red stack s1: partial land pending")
        self.assertIn("in-flight stack s2", SL.overlap_reason(7, {"a.py"}, [("s2", {7: {"a.py"}})]))

    def test_a_shared_hand_written_file_names_the_red_stack_and_generated_files_are_exempt(self):
        red_entry = [("s1", SL.RedPending({8: {"a.py", "autobot-frontend/src/i18n/locales/en.json"}}))]
        self.assertEqual(SL.overlap_reason(5, {"a.py"}, red_entry),
                         "shares a.py with #8 of red stack s1: partial land pending")
        loc = "autobot-frontend/src/i18n/locales/en.json"
        self.assertEqual(SL.overlap_reason(5, {loc}, red_entry, lambda sid, m, f: ""), "")       # disjoint keys: ok
        self.assertEqual(SL.overlap_reason(5, {loc}, red_entry, lambda sid, m, f: "both change key a"),
                         f"shares {loc} with #8 of red stack s1: partial land pending (both change key a)")
        gen = sorted(SL.GENERATED_FILES)[0]
        self.assertEqual(SL.overlap_reason(5, {gen}, [("s1", SL.RedPending({8: {gen}}))]), "")
        self.assertIn("shares " + gen, SL.overlap_reason(5, {gen}, [("s1", {8: {gen}})]))    # in-flight: still defers

    def test_run_reads_are_cached_per_planning_pass_and_only_when_concluded(self):
        calls = []
        read = lambda st: calls.append(1) or ("completed", "failure", "", "")
        with mock.patch.object(SL, "run_info", side_effect=read):
            SL.run_status(red())
            SL.run_status(red())
            self.assertEqual(len(calls), 2)                              # no pass open: every read asks
            SL.begin_planning_pass()
            self.addCleanup(setattr, SL, "_RUN_READS", None)
            SL.run_status(red())
            SL.run_status(red())
            SL.partial_pending(red())
        self.assertEqual(len(calls), 3)

    def test_plan_prs_defers_a_pending_stacks_member_and_admits_it_once_released(self):
        facts = {"headRefOid": "h7"}
        beside = [("s1", SL.RedPending({7: {"a.py"}}))]
        with mock.patch.multiple(SL, pr_facts=mock.Mock(return_value=facts), check_pr=mock.Mock(return_value=[]),
                                 pr_files=mock.Mock(return_value=["a.py"]), behind_by=mock.Mock(return_value=0),
                                 inflight_overlap=mock.DEFAULT) as m, mock.patch("builtins.print") as pr:
            m["inflight_overlap"].side_effect = lambda n, files, inflight, head: SL.overlap_reason(n, files, inflight)
            ok, _ = SL.plan_prs([7], 1, inflight=beside)
            self.assertEqual(ok, [])
            self.assertIn("DEFERRED #7: member of red stack s1: partial land pending",
                          [c.args[0].split(";")[0] for c in pr.call_args_list][0])
            ok, _ = SL.plan_prs([7], 1, inflight=[])                     # verdict recorded: not beside any more
        self.assertEqual(ok, [(7, "h7")])


class Verdict(unittest.TestCase):
    def setUp(self):
        self.saved = []
        for name, kw in (("save", {"side_effect": lambda st: self.saved.append(json.loads(json.dumps(st)))}),
                         ("warn_out", {}), ("retire_stack", {"return_value": []}), ("stack_tips", {})):
            p = mock.patch.object(SL, name, **kw)
            p.start()
            self.addCleanup(p.stop)

    def test_a_partial_land_that_merged_records_landed(self):
        st = red(landed=[7])
        SL.finish_partial(st, [8], None)
        self.assertEqual(st["partial_verdict"], {"verdict": "landed"})
        self.assertEqual(self.saved[-1]["partial_landed"]["landed"], [7])

    def test_nothing_merged_but_the_culprits_ejected_records_ejected(self):
        st = red()
        SL.finish_partial(st, [7, 8], None)
        self.assertEqual(self.saved[-1]["partial_verdict"], {"verdict": "ejected"})

    def test_a_merge_that_failed_midway_with_nothing_landed_stays_pending_until_the_tries_run_out(self):
        st = red()
        for tries in range(1, SL.PARTIAL_MAX_TRIES):
            SL.finish_partial(st, [8], "merge failed")
            self.assertNotIn("partial_verdict", st)
            self.assertEqual(st["partial_tries"], tries)
        SL.finish_partial(st, [8], "merge failed")
        self.assertEqual(st["partial_verdict"]["verdict"], "refused")
        self.assertIn("merge failed", st["partial_verdict"]["why"])
        self.assertEqual(SL.PARTIAL_MAX_TRIES, 3)

    def test_a_transient_problem_is_not_counted_as_a_try_a_gate_verdict_is(self):
        for problem in ("#7 refused by gate step-timeout: merge took too long", "metadata checks at head: x:pending",
                        "#7: mergeable=UNKNOWN"):
            st = red()
            SL.finish_partial(st, [8], problem)
            self.assertNotIn("partial_tries", st, problem)
            self.assertNotIn("partial_verdict", st)
        for problem in ("#7 refused by gate main-moved: live main != expected",
                        "no ledger approve at head abc pending"):
            st = red()
            SL.finish_partial(st, [8], problem)
            self.assertEqual(st["partial_tries"], 1, problem)

    def test_failed_ejects_are_not_ejected_they_are_a_try(self):
        st = red()
        SL.finish_partial(st, [7, 8], None, ["#7: label failed"])
        self.assertNotIn("partial_verdict", st)
        self.assertEqual(st["partial_tries"], 1)

    def test_clear_ejects_record_ejected(self):
        st = red()
        SL.finish_partial(st, [7, 8], None, [])
        self.assertEqual(st["partial_verdict"], {"verdict": "ejected"})

    def test_a_refused_partial_land_records_refused_and_releases_the_members(self):
        st = red()
        with self.assertRaises(SystemExit):
            SL.refuse_partial(st, "unattributed failure: j")
        self.assertEqual(self.saved[-1]["partial_verdict"]["verdict"], "refused")
        self.assertFalse(SL.partial_pending(self.saved[-1], RED))

    def test_cmd_land_partial_records_a_refusal_for_an_unattributed_stack_and_for_untested_main(self):
        for mark, plan in (("", ("unattributed failure: j", [], [], {}, [])), ("s0", None)):
            self.saved.clear()
            patches = dict(load=red(), untested_since=mark, split_gate=None, note_attributed_culprits=None,
                           refuse_unattributed_signal=None)
            with mock.patch.multiple(SL, **{k: mock.Mock(return_value=v) for k, v in patches.items()}), \
                    mock.patch.object(SL, "attribute_red_stack", return_value=plan), mock.patch("builtins.print"):
                with self.assertRaises(SystemExit):
                    SL.cmd_land_partial("s1")
            self.assertEqual(self.saved[-1]["partial_verdict"]["verdict"], "refused")

    def test_a_red_main_leaves_the_stack_pending_with_a_named_line(self):
        st = red(rerun=True, base="m")
        with mock.patch.object(SL, "run_info", return_value=("completed", "failure", "", "")), \
                mock.patch.object(SL, "main_ci_why", return_value="main ci red"), mock.patch("builtins.print") as pr:
            with self.assertRaises(SystemExit):
                SL.split_gate(st, lambda why: SL.refuse_partial(st, why))
        self.assertEqual(self.saved, [])
        self.assertNotIn("partial_verdict", st)
        self.assertIn("partial land pending: main CI is red: main ci red", [c.args[0] for c in pr.call_args_list])

    def test_a_retired_branch_gate_refusal_records_refused(self):
        st2 = red(retired={"reason": "x", "tips": {}}, branch="stack/s1", tip="t")
        with mock.patch.object(SL, "remote_tip", return_value=""), mock.patch("builtins.print"):
            with self.assertRaises(SystemExit):
                SL.need_branch(st2, "re-running", lambda why: SL.refuse_partial(st2, why))
        self.assertEqual(self.saved[-1]["partial_verdict"]["verdict"], "refused")

    def test_an_in_flight_clash_in_land_partial_records_refused(self):
        st = red(base="m")
        newer = {"id": "new", "prs": [{"pr": 8}]}
        with mock.patch.object(SL, "inflight_stacks", return_value=[newer]), mock.patch("builtins.print"):
            with self.assertRaises(SystemExit):
                SL.land_partial(st, [], [7, 8], [{"name": "j"}])
        self.assertEqual(self.saved[-1]["partial_verdict"]["verdict"], "refused")
        self.assertIn("nothing merged", self.saved[-1]["partial_verdict"]["why"])

    def test_unreadable_jobs_stay_pending_with_a_named_line(self):
        with mock.patch.multiple(SL, ensure_scratch=mock.DEFAULT, member_files=mock.DEFAULT, run_jobs=mock.DEFAULT), \
                mock.patch("builtins.print") as pr:
            SL.run_jobs.return_value = None
            with self.assertRaises(SystemExit):
                SL.attribute_red_stack(red())
        self.assertIn("partial land pending: the run's jobs could not be read", pr.call_args_list[0].args[0])
        self.assertEqual(self.saved, [])

    def test_the_rerun_once_path_records_no_verdict(self):
        st = red()
        with mock.patch.object(SL, "load", return_value=st), mock.patch.object(SL, "untested_since", return_value=""), \
                mock.patch.object(SL, "refuse_unattributed_signal"), mock.patch.object(SL, "split_gate", return_value=2):
            self.assertEqual(SL.cmd_land_partial("s1"), 2)
        self.assertNotIn("partial_verdict", st)
        self.assertEqual(self.saved, [])


if __name__ == "__main__":
    unittest.main()
