"""stack-land: two concurrent stacks (refusal + deferral), partial land of a red stack (selection), and eligible-only
--max planning (SKIPPED instead of STOP). Pure: no network, no git."""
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
        self.assertEqual(landable, [1, 3, 4])           # #4 touches b.py, but only t_b.py is named
        self.assertEqual(SL.partial_plan(self.ORDER, self.FILES, [self.job({2: ["b.py"]})])[2], [1, 3])   # b.py named

    def test_member_touching_a_named_file_is_held_back_even_if_unattributed(self):
        files = {**self.FILES, 3: {"c.py", "t_b.py"}}
        _, culprits, landable = SL.partial_plan(self.ORDER, files, [self.job({2: ["t_b.py"]})])
        self.assertEqual(landable, [1, 4])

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
        log = "2026-12-15T10:00:00.1234567Z FAILED repo_tests/t_b.py::test_x - assert\n2026-12-15T10:00:01Z E  boom\n"
        res = SL.parse_job_log(log)
        self.assertEqual(res["fails"], ["repo_tests/t_b.py::test_x - assert"])
        self.assertEqual(SL.attribute(res, {2: {"repo_tests/t_b.py"}, 3: {"c.py"}}, True), {2: ["repo_tests/t_b.py"]})


class PartialLand(unittest.TestCase):
    def test_lands_each_member_at_its_own_head_without_the_tree_check_and_labels_culprits(self):
        st = {"id": "s1", "base": "m", "landed": [],
              "prs": [{"pr": n, "head": f"h{n}", "tree": f"t{n}"} for n in (1, 2, 3)]}
        calls = []
        with mock.patch.object(SL, "member_gates", return_value=[1, 3]) as gates, \
                mock.patch.object(SL, "freeze_heads"), mock.patch.object(SL, "restore_labels", return_value=([], [])), \
                mock.patch.object(SL, "land_one", side_effect=lambda st, s, tree_check=True:
                                  calls.append((s["pr"], tree_check)) or st["landed"].append(s["pr"])), \
                mock.patch.object(SL, "eject_red", return_value=[]) as eject, mock.patch("builtins.print"):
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
