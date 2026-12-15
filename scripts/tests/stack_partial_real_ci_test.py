"""stack-land --land --partial against REAL CI data (fixtures in real_ci_fixtures/): the product repo's ci.yml graph,
three real red stack runs (job lists + the owning stacks' member file sets) and trimmed real job logs. No network."""
import importlib.machinery, importlib.util, json, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIX = HERE / "real_ci_fixtures"


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(HERE.parent / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_real", "stack-land")
GRAPH = SL.needs_graph((FIX / "ci_needs.yml").read_text(encoding="utf-8"))


def run(rid):
    d = json.loads((FIX / f"run_{rid}.json").read_text(encoding="utf-8"))
    return d["order"], {int(k): set(v) for k, v in d["files"].items()}, [tuple(j) for j in d["jobs"]]


def log(name):
    return (FIX / f"{name}.log").read_text(encoding="utf-8")


class RealGraph(unittest.TestCase):
    def test_templated_and_reusable_names_map_to_their_job_ids(self):
        key = lambda n: SL.job_key(n, GRAPH)
        self.assertEqual(key("python-suite shard 3/8"), "python-shard")
        self.assertEqual(key("python-suite shard ${{ matrix.shard }}/${{ strategy.job-total }}"), "python-shard")
        self.assertEqual(key("python-suite"), "python-suite")
        self.assertEqual(key("provision-packages (pool)"), "provision-packages")
        self.assertEqual(key("provision-packages${{ ((matrix.pool && '') || '') }}"), "provision-packages")
        self.assertEqual(key("run-security / Secret Detection (whole tree)"), "run-security")
        self.assertEqual(key("run-security"), "run-security")
        self.assertEqual(key("Unit & Integration Tests"), "unit-tests")
        self.assertIsNone(key("no such job"))

    def test_every_job_of_every_real_run_maps(self):
        for rid in ("49497113006", "49530370825", "49527983419"):
            for _, name, _ in run(rid)[2]:
                self.assertIsNotNone(SL.job_key(name, GRAPH), name)


class RealRuns(unittest.TestCase):
    def plan(self, rid, logs):
        order, files, rows = run(rid)
        down = SL.downstream_failures(rows, GRAPH)
        jobs = []
        for _, name, concl in rows:
            if concl in SL.FAIL_CONCLUSIONS and name not in down:
                res = SL.parse_job_log(logs[name])
                jobs.append({"name": name, "conclusion": concl, "gap": res["gap"],
                             "who": SL.attribute_log(res, files) if not res["gap"] else {}})
        return SL.partial_plan(order, files, jobs, [], SL.coverage_problem(rows, GRAPH)), down

    def test_python_suite_red_run_plans_the_owners_of_shard_1_and_3_as_culprits(self):
        (why, culprits, landable), down = self.plan("49497113006", {
            "python-suite shard 1/8": log("shard1"), "python-suite shard 3/8": log("shard3")})
        self.assertEqual(why, "")
        self.assertEqual(culprits, [23188, 22663])
        self.assertEqual(landable, [23213, 22640, 22793, 23157])
        self.assertEqual(down, {"python-suite"})         # the aggregate is downstream of the shards, not a failure

    def test_deployment_check_skipped_by_design_is_not_a_mask(self):
        _, _, rows = run("49497113006")
        self.assertIn(("deployment-check", "skipped"), [(n, c) for _, n, c in rows])
        self.assertEqual(SL.coverage_problem(rows, GRAPH), "")

    def test_short_check_red_runs_are_refused_as_masked_even_when_short_check_is_attributed(self):
        for rid in ("49530370825", "49527983419"):
            order, files, rows = run(rid)
            why = SL.coverage_problem(rows, GRAPH)
            self.assertIn("masked/upstream-failed downstream of ", why)
            self.assertIn("short-check", why)
            self.assertIn("python-shard", why)
            self.assertNotIn("not found in the ci.yml needs graph", why)
        res = SL.parse_job_log(log("short_check_1329"))
        self.assertEqual(res["gap"], "")
        order, files, rows = run("49530370825")
        self.assertIn(23120, SL.attribute_log(res, files))         # attributed, and still refused: its shards never ran
        self.assertIn("masked", SL.partial_plan(order, files, [], [], SL.coverage_problem(rows, GRAPH))[0])

    def test_aggregates_are_downstream_of_the_failed_need(self):
        _, _, rows = run("49530370825")
        self.assertEqual(SL.downstream_failures(rows, GRAPH), {
            "Unit & Integration Tests", "api-wiring", "code-quality", "migration-matrix", "python-suite",
            "smoke-test", "startup-import-smoke", "verify-generated-types"})

    def test_must_run_is_read_through_the_shards_not_the_always_failing_aggregate(self):
        _, _, rows = run("49497113006")
        self.assertEqual(SL.must_run_problem(rows, GRAPH), "")
        no_shards = [r for r in rows if not r[1].startswith("python-suite shard")]
        self.assertIn("python-shard", SL.must_run_problem(no_shards, GRAPH))
        skipped = [(i, n, "skipped" if n.startswith("python-suite shard") else c) for i, n, c in rows]
        self.assertIn("did not run to a verdict", SL.must_run_problem(skipped, GRAPH))


class RealLogs(unittest.TestCase):
    def test_pytest_cases_come_from_the_failures_section_not_from_failed_lines(self):
        res = SL.parse_job_log(log("shard3"))
        self.assertEqual(res["gap"], "")
        self.assertEqual(len(res["cases"]), 2)
        self.assertEqual(res["reported"], 2)

    def test_a_case_count_below_the_reported_failures_is_a_gap(self):
        cut = "\n".join(l for l in log("shard3").splitlines() if not SL.CASE_RE.match(SL.LOG_STAMP_RE.sub("", l)))
        self.assertIn("reports 2 failed but only", SL.parse_job_log(cut + "\nPost job cleanup.\n")["gap"])

    def test_a_test_named_truncated_is_not_a_truncation_notice(self):
        text = log("shard1") + "extractor_test.py::TestExtractClaims::test_content_truncated_to_budget\n"
        self.assertEqual(SL.parse_job_log(text)["gap"], "")
        self.assertTrue(SL.parse_job_log(log("shard1") + "##[warning]The log was truncated\n")["gap"])

    def test_app_log_noise_is_not_a_failure_and_names_no_file(self):
        noise = ("2026-12-15T09:00:00Z ERROR api.advanced_control:advanced_control.py:123 request failed\n"
                 "2026-12-15T09:00:01Z ERROR autobot.x: autobot-backend/api/terminal_workspace.py boom\n")
        res = SL.parse_job_log(log("shard1") + noise)
        self.assertEqual(res["fails"], [])
        self.assertNotIn("terminal_workspace", " ".join(res["fblk"]))

    def test_guard_id_names_the_members_who_own_the_guard(self):
        _, files, _ = run("49497113006")
        who = SL.slug_hits(SL.parse_job_log(log("shard1")), files)
        self.assertEqual(sorted(who), [23188])
        self.assertTrue(all("exception_text_to_client" in f for f in who[23188]))


class SecondPartialLand(unittest.TestCase):
    def test_a_second_partial_land_is_refused_while_main_is_untested(self):
        from unittest import mock
        with mock.patch.object(SL, "load", return_value={"id": "s2", "prs": []}), \
                mock.patch.object(SL, "untested_since", return_value="s1"), \
                mock.patch.object(SL, "split_gate") as gate:
            with self.assertRaises(SystemExit):
                SL.cmd_land_partial("s2")
        gate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
