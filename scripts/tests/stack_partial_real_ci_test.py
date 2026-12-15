"""stack-land --land --partial against REAL CI data (fixtures in real_ci_fixtures/): the product repo's ci.yml graph,
three real red stack runs (job lists + the owning stacks' member file sets) and trimmed real job logs. No network."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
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


def churn(rid):
    return json.loads((FIX / f"run_{rid}.json").read_text(encoding="utf-8"))["churn"]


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
                             "cases": SL.attribute_cases(res, files), "who": SL.attribute_log(res, files)})
        self.jobs = jobs
        return SL.partial_plan(order, files, jobs, [], SL.coverage_problem(rows, GRAPH), churn(rid)), down

    def test_python_suite_red_run_is_refused_for_the_case_nobody_owns(self):
        """Shard 3's first case names only a test file no member changes (per-case attribution, N1): refused."""
        (why, culprits, landable), down = self.plan("49497113006", {
            "python-suite shard 1/8": log("shard1"), "python-suite shard 3/8": log("shard3")})
        self.assertIn("unattributed failure case(s) in python-suite shard 3/8", why)
        self.assertIn("test_a_failing_health_is_streamed_as_the_unhealthy_frame_without_its_cause", why)
        self.assertEqual((culprits, landable), ([], []))
        self.assertEqual(down, {"python-suite"})         # the aggregate is downstream of the shards, not a failure

    def test_with_that_case_owned_the_plan_names_slug_only_co_culprits(self):
        owned = log("shard3").split("\n")
        a = next(i for i, l in enumerate(owned) if "test_a_failing_health" in l and "_ test_" in l)
        b = next(i for i, l in enumerate(owned) if "_ test_exception_text_does_not" in l)
        shard3 = "\n".join(owned[:a] + owned[b:]).replace("2 failed", "1 failed")
        (why, culprits, landable), _ = self.plan("49497113006", {
            "python-suite shard 1/8": log("shard1"), "python-suite shard 3/8": shard3})
        self.assertEqual(why, "")
        # shard 3 names files (23188, 22663); shard 1's guard-floor case is owned by its guard id only (23188), so
        # every member adding or deleting files is a co-culprit: only the member that changes files in place lands
        self.assertEqual(culprits, [23213, 23188, 22793, 23157, 22663, 23118, 22588])
        self.assertEqual(landable, [22640])
        self.assertEqual(SL.slug_only_cases(self.jobs), [("python-suite shard 1/8", SL.parse_job_log(
            log("shard1"))["cases"][0], [23188])])

    def test_slug_only_without_churn_leaves_the_slug_owner_the_only_culprit(self):
        order, files, _ = run("49497113006")
        res = SL.parse_job_log(log("shard1"))
        job = {"name": "s1", "conclusion": "failure", "gap": "", "cases": SL.attribute_cases(res, files),
               "who": SL.attribute_log(res, files)}
        self.assertEqual(SL.partial_plan(order, files, [job])[1], [23188])
        self.assertEqual(SL.partial_plan(order, files, [job], churn=[22640])[1], [23188, 22640])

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


class LeafGuard(unittest.TestCase):
    ALLOWED = {"api-wiring", "code-quality", "deployment-check", "fan-out", "frontend-related-specs",
               "migration-matrix", "run-ai-security-review", "run-auto-fix-types", "run-codeql",
               "run-npm-package-tests", "run-security", "run-slm-frontend", "smoke-test",
               "startup-import-smoke", "unit-tests", "verify-generated-types", "verify-precommit-config"}

    def test_the_leaf_set_of_the_real_graph_is_an_explicit_allowlist(self):
        """A skipped leaf is exempt from the masking rule: a NEW leaf test job must be reviewed, not silently exempt."""
        leaves = {k for k in GRAPH if not any(k in g["needs"] for g in GRAPH.values())}
        self.assertEqual(leaves, self.ALLOWED)


class PerCaseAttribution(unittest.TestCase):
    TWO_CASES = (
        "Complete job name: python-suite shard 2/8\n=== FAILURES ===\n_ test_owned _\n"
        "autobot-backend/api/terminal_workspace.py:10: in f\nE   boom\n"
        "_ test_orphan _\ntests/conftest.py:5: in fixture\nE   setup broke\n"
        "=== short test summary info ===\n=== 2 failed, 5 passed in 3.00s ===\nPost job cleanup.\n")

    def jobs(self, text=None):
        _, files, _ = run("49497113006")
        res = SL.parse_job_log(text or self.TWO_CASES)
        return files, [{"name": "python-suite shard 2/8", "conclusion": "failure", "gap": res["gap"],
                        "cases": SL.attribute_cases(res, files), "who": SL.attribute_log(res, files)}]

    def test_each_case_is_attributed_on_its_own_evidence(self):
        _, jobs = self.jobs()
        self.assertEqual([bool(c["who"]) for c in jobs[0]["cases"]], [True, False])
        self.assertEqual(sorted(jobs[0]["who"]), [22663])

    def test_one_case_naming_only_a_file_no_member_changes_refuses_the_land(self):
        files, jobs = self.jobs()
        why, culprits, landable = SL.partial_plan([22663, 22640], files, jobs)
        self.assertIn("unattributed failure case(s)", why)
        self.assertIn("test_orphan", why)
        self.assertEqual((culprits, landable), ([], []))

    def test_the_whole_log_would_have_attributed_it_but_per_case_does_not(self):
        files, jobs = self.jobs()
        self.assertTrue(jobs[0]["who"])                       # job level looks fine: one case names a member file
        self.assertTrue(SL.partial_plan([22663], files, jobs)[0])


def no_note():
    """The partial-land refusal path reads the red run to record culprits (#228): tests of the refusal alone stub it."""
    from unittest import mock
    return mock.patch.object(SL, "note_attributed_culprits")


class PartialCommand(unittest.TestCase):
    """cmd_land_partial end to end with the network and git stubbed: refusals and the slug-only report."""
    def run_cmd(self, logs, rid="49497113006", extra=None):
        order, files, rows = run(rid)
        st = {"id": "s1", "prs": [{"pr": n} for n in order], "landed": []}
        fake = lambda path, *a: (0, logs[int(path.split("/jobs/")[1].split("/")[0])], "")
        patches = dict(load=st, untested_since="", split_gate=None, ensure_scratch=None, member_files=files,
                       run_jobs=rows, stack_graph=GRAPH, member_churn=churn(rid), record_culprits=None,
                       tip_files=set().union(*files.values()))
        from unittest import mock
        with mock.patch.multiple(SL, **{k: mock.Mock(return_value=v) for k, v in patches.items()}), \
                mock.patch.object(SL, "gh_api", side_effect=fake), \
                mock.patch.object(SL, "land_partial", return_value=0) as land, mock.patch("builtins.print") as pr:
            try:
                rc = SL.cmd_land_partial("s1")
            except SystemExit as e:
                rc = e
        return rc, land, [str(c.args[0]) for c in pr.call_args_list]

    def test_a_second_partial_land_is_refused_before_anything_is_read(self):
        from unittest import mock
        with mock.patch.object(SL, "load", return_value={"id": "s2", "prs": []}), \
                mock.patch.object(SL, "untested_since", return_value="s1"), no_note(), \
                mock.patch.object(SL, "split_gate") as gate, mock.patch.object(SL, "run_jobs") as rj, \
                mock.patch.object(SL, "die", side_effect=SystemExit(1)) as die:
            with self.assertRaises(SystemExit):
                SL.cmd_land_partial("s2")
        self.assertIn("untested since partial land of s1", die.call_args.args[0])
        gate.assert_not_called()
        rj.assert_not_called()

    def test_slug_only_case_is_reported_with_its_member_and_lands_with_co_culprits(self):
        owned = log("shard3").split("\n")
        a = next(i for i, l in enumerate(owned) if "test_a_failing_health" in l and "_ test_" in l)
        b = next(i for i, l in enumerate(owned) if "_ test_exception_text_does_not" in l)
        shard3 = "\n".join(owned[:a] + owned[b:]).replace("2 failed", "1 failed")
        logs = {152381140619: log("shard1"), 152381140636: shard3}
        rc, land, out = self.run_cmd(logs)
        self.assertEqual(rc, 0)
        land.assert_called_once()
        self.assertEqual(land.call_args.args[2], [22640])                 # landable
        self.assertEqual(sorted(land.call_args.args[1]), sorted(churn("49497113006")))   # culprits
        line = next(l for l in out if "SLUG-ONLY" in l)
        self.assertIn("#23188", line)
        self.assertIn("main stays untested", line)

    def test_an_orphan_case_refuses_the_command_and_lands_nothing(self):
        logs = {152381140619: PerCaseAttribution.TWO_CASES, 152381140636: log("shard3")}
        rc, land, out = self.run_cmd(logs)
        self.assertIsInstance(rc, SystemExit)
        land.assert_not_called()


class SecondPartialLand(unittest.TestCase):
    def test_a_second_partial_land_is_refused_while_main_is_untested(self):
        from unittest import mock
        with mock.patch.object(SL, "load", return_value={"id": "s2", "prs": []}), \
                mock.patch.object(SL, "untested_since", return_value="s1"), no_note(), \
                mock.patch.object(SL, "split_gate") as gate:
            with self.assertRaises(SystemExit):
                SL.cmd_land_partial("s2")
        gate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
