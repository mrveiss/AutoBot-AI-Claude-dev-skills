"""stack-land satellite gate (#253). Satellites never run on main commits: the base is read from a REFERENCE stack run
(newest other stack with tip_tree == this stack's base_tree, else the newest fully landed stack whose tip is an
ancestor of the base). Red on tip + green at the reference blocks; red on both, cancelled-only or no reference is a
notice; unfinished waits (bounded); a lookup error never passes."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, json, unittest
from pathlib import Path
from unittest import mock

from _sandbox import fake_ledger

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_sat", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_sat", loader))
loader.exec_module(SL)
NOW = SL.datetime.datetime.now(SL.datetime.timezone.utc)


def ts(age_s=0):
    return (NOW - SL.datetime.timedelta(seconds=age_s)).strftime("%Y-%m-%dT%H:%M:%SZ")


def row(rid, wf, name, path=".github/workflows/x.yml", status="completed", concl="failure", started=None):
    return "\t".join([str(rid), wf, name, path, status, concl, f"https://x/runs/{rid}", started or ts()])


class Sat(unittest.TestCase):
    def setUp(self):
        self.st = {"id": "cur", "run_id": 5, "tip": "tipsha", "base": "basesha", "base_tree": "BT", "prs": []}
        self.written = []
        SL._SATELLITE_MEMO.clear()
        SL._REFERENCE_MEMO.clear()
        self.addCleanup(SL._SATELLITE_MEMO.clear)
        self.addCleanup(SL._REFERENCE_MEMO.clear)
        self.addCleanup(lambda: [f.unlink() for f in self.written])
        self.ancestors = set()
        self.git_rc = None
        p = mock.patch.object(SL, "git", mock.Mock(side_effect=lambda *a, **k: (
            self.git_rc if self.git_rc is not None else 0 if a[-2] in self.ancestors else 1, "", "")))
        p.start()
        self.addCleanup(p.stop)

    def stack(self, sid, tip, tree, created, landed=True):
        """A stack state like production: members landed or not, tip tree, created time."""
        st = {"id": sid, "tip": tip, "tip_tree": tree, "created": created, "prs": [{"pr": 1}],
              "landed": [1] if landed else []}
        f = SL.STATE / f"{sid}.json"
        f.write_text(json.dumps(st), encoding="utf-8")
        self.written.append(f)

    def fake(self, tip_rows, at_ref=None, tip_rc=0, ref_rc=0):
        """Production shape: NO runs at the main (base) sha; `at_ref` = {(workflow_id, sha): [conclusions newest first]}."""
        self.paths = []

        def gh(path, *extra):
            self.paths.append(path)
            if "/actions/runs?" in path:
                return tip_rc, "\n".join(tip_rows), ""
            wf = path.split("/workflows/")[1].split("/")[0]
            sha = path.split("head_sha=")[1].split("&")[0]
            return ref_rc, "\n".join((at_ref or {}).get((wf, sha), [])), ""
        p = mock.patch.object(SL, "gh_api", gh)
        p.start()
        self.addCleanup(p.stop)

    def gate(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            return SL.satellite_problem(self.st), err.getvalue()

    # -- the reference
    def test_red_on_tip_green_at_the_tree_matched_stack_blocks_and_never_reads_the_main_sha(self):
        self.stack("r1", "reftip", "BT", "2026-12-19T10:00:00")
        self.fake([row(9, "11", "SSOT Coverage")], {("11", "reftip"): ["success"]})
        (gate, why, transient), _ = self.gate()
        self.assertEqual((gate, transient), ("satellites", False))
        self.assertEqual(why, "satellite SSOT Coverage red on tip, green on base: https://x/runs/9")
        self.assertIn("workflows/11/runs?head_sha=reftip", self.paths[-1])
        self.assertFalse([p for p in self.paths if "basesha" in p])

    def test_several_stacks_sharing_a_tip_tree_use_the_newest_created(self):
        self.stack("old", "oldtip", "BT", "2026-12-18T10:00:00")
        self.stack("new", "newtip", "BT", "2026-12-19T10:00:00")
        self.stack("other", "othertip", "XX", "2026-12-20T10:00:00")
        self.assertEqual(SL.reference_stack(self.st), ("newtip", False))

    def test_the_current_stack_is_never_its_own_reference(self):
        self.stack("cur", "tipsha", "BT", "2026-12-20T10:00:00")
        self.assertEqual(SL.reference_stack(self.st), ("", False))

    def test_no_tree_match_falls_back_to_the_newest_landed_ancestor_and_says_approximate(self):
        self.stack("a", "anc1", "T1", "2026-12-17T10:00:00")
        self.stack("b", "anc2", "T2", "2026-12-18T10:00:00")
        self.stack("c", "notanc", "T3", "2026-12-19T10:00:00")
        self.stack("d", "unlanded", "T4", "2026-12-20T10:00:00", landed=False)
        self.ancestors = {"anc1", "anc2", "unlanded"}
        self.assertEqual(SL.reference_stack(self.st), ("anc2", True))
        self.fake([row(9, "11", "actionlint")], {("11", "anc2"): ["success"]})
        (gate, why, _), err = self.gate()
        self.assertIsNone(gate)
        self.assertIn("green on approximate reference anc2, not blocking", err)
        self.assertEqual(why, "")

    def test_an_ancestry_lookup_failure_is_pending_not_no_reference(self):
        self.stack("a", "anc1", "T1", "2026-12-17T10:00:00")
        for rc in (2, 3):
            SL._REFERENCE_MEMO.clear()
            self.git_rc = rc
            self.assertEqual(SL.reference_stack(self.st), (None, False))
        self.fake([row(9, "11", "lint")])
        (gate, _, transient), _ = self.gate()
        self.assertEqual((gate, transient), ("satellites", True))
        with mock.patch.object(SL, "git", side_effect=SL.subprocess.TimeoutExpired("git", 1)):
            SL._REFERENCE_MEMO.clear()
            self.assertEqual(SL.reference_stack(self.st), (None, False))

    def test_a_candidate_with_a_missing_object_is_skipped_and_the_scan_continues(self):
        self.stack("a", "anc1", "T1", "2026-12-17T10:00:00")
        self.stack("b", "missing", "T2", "2026-12-18T10:00:00")
        rcs = {"missing": 128, "anc1": 0}
        with mock.patch.object(SL, "git", lambda *a, **k: (rcs[a[-2]], "", "")):
            self.assertEqual(SL.reference_stack(self.st), ("anc1", True))
        SL._REFERENCE_MEMO.clear()
        with mock.patch.object(SL, "git", lambda *a, **k: (128, "", "")):
            self.assertEqual(SL.reference_stack(self.st), ("", False))

    def test_the_ancestry_scan_is_capped_and_timed(self):
        for i in range(SL.SATELLITE_REF_SCAN + 5):
            self.stack(f"s{i}", f"t{i}", f"T{i}", f"2026-12-{10 + i // 10:02d}T10:{i:02d}:00")
        calls = []
        with mock.patch.object(SL, "git", lambda *a, **k: (calls.append(k), (1, "", ""))[1]):
            self.assertEqual(SL.reference_stack(self.st), ("", False))
        self.assertEqual(len(calls), SL.SATELLITE_REF_SCAN)
        self.assertTrue(all(k.get("timeout") == SL.GIT_STEP_TIMEOUT for k in calls))

    def test_the_reference_is_memoised_per_stack_and_base_tree(self):
        self.stack("r1", "reftip", "BT", "2026-12-19T10:00:00")
        SL.reference_stack(self.st)
        with mock.patch.object(SL, "stack_states", side_effect=AssertionError("re-read")):
            self.assertEqual(SL.reference_stack(self.st), ("reftip", False))

    def test_a_missing_base_tree_skips_the_tree_match(self):
        self.st.pop("base_tree")
        self.stack("a", "reftip", None, "2026-12-19T10:00:00")
        self.assertEqual(SL.reference_stack(self.st), ("", False))

    def test_no_reference_is_a_notice_never_green_on_base(self):
        self.fake([row(9, "11", "actionlint")])
        (gate, _, _), err = self.gate()
        self.assertIsNone(gate)
        self.assertIn("notice: no reference run for actionlint", err)
        self.assertNotIn("green", err)

    # -- verdicts
    def test_red_on_both_is_a_notice(self):
        self.stack("r1", "reftip", "BT", "2026-12-19T10:00:00")
        self.fake([row(9, "11", "actionlint")], {("11", "reftip"): ["failure"]})
        (gate, _, _), err = self.gate()
        self.assertIsNone(gate)
        self.assertIn("red on tip and on base (pre-existing)", err)

    def test_a_newer_cancelled_run_cannot_hide_a_success_and_cancelled_only_is_its_own_notice(self):
        self.stack("r1", "reftip", "BT", "2026-12-19T10:00:00")
        self.fake([row(9, "11", "lint")], {("11", "reftip"): ["cancelled", "success"]})
        self.assertEqual(self.gate()[0][0], "satellites")
        self.assertIn("per_page=5", self.paths[-1])
        SL._SATELLITE_MEMO.clear()
        self.fake([row(9, "11", "lint")], {("11", "reftip"): ["cancelled"]})
        (gate, _, _), err = self.gate()
        self.assertIsNone(gate)
        self.assertIn("only cancelled runs at the reference", err)
        SL._SATELLITE_MEMO.clear()
        self.fake([row(9, "11", "lint")], {})
        self.assertIn("no run at the reference", self.gate()[1])

    def test_the_tracked_ci_run_green_satellites_and_older_runs_are_ignored(self):
        self.stack("r1", "reftip", "BT", "2026-12-19T10:00:00")
        self.fake([row(5, "1", "CI", ".github/workflows/ci.yml"), row(6, "2", "CI", ".github/workflows/ci.yml@refs/heads/x"),
                   row(7, "3", "smoke", concl="success"), row(9, "11", "lint", concl="failure"),
                   row(10, "11", "lint", concl="success")], {("11", "reftip"): ["success"]})
        self.assertEqual(self.gate()[0], (None, "", False))

    def test_an_unfinished_satellite_is_transient_pending(self):
        self.fake([row(9, "11", "Co-located Smoke", status="in_progress", concl="")])
        (gate, why, transient), _ = self.gate()
        self.assertEqual((gate, transient), ("satellites", True))
        self.assertIn("is in_progress", why)

    def test_lookup_errors_never_pass(self):
        self.fake([], tip_rc=1)
        (gate, _, transient), _ = self.gate()
        self.assertEqual((gate, transient), ("satellites", True))
        SL._REFERENCE_MEMO.clear()
        self.stack("r1", "reftip", "BT", "2026-12-19T10:00:00")
        self.fake([row(9, "11", "actionlint")], ref_rc=1)
        (gate, why, transient), _ = self.gate()
        self.assertEqual((gate, transient), ("satellites", True))
        self.assertIn("reference run unreadable", why)

    def test_the_gate_is_memoised_so_notices_print_once_but_pending_is_re_read(self):
        self.fake([row(9, "11", "actionlint")])
        self.gate()
        n = len(self.paths)
        _, err = self.gate()
        self.assertEqual((len(self.paths), err), (n, ""))
        self.fake([row(9, "11", "lint", status="queued", concl="")])
        SL._SATELLITE_MEMO.clear()
        self.gate()
        n = len(self.paths)
        self.gate()
        self.assertGreater(len(self.paths), n)

    # -- through member_gates
    def through_member_gates(self):
        err = io.StringIO()
        with mock.patch.object(SL, "reconcile_merged"), mock.patch.object(SL, "live_main", return_value="basesha"), \
             contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as e:
            SL.member_gates(self.st)
        return e.exception.code, err.getvalue()

    def test_member_gates_refuses_on_a_regression_with_exit_1(self):
        self.stack("r1", "reftip", "BT", "2026-12-19T10:00:00")
        self.fake([row(9, "11", "SSOT Coverage")], {("11", "reftip"): ["success"]})
        rc, err = self.through_member_gates()
        self.assertEqual(rc, 1)
        self.assertIn("refused by gate satellites: satellite SSOT Coverage red on tip, green on base: https://x/runs/9", err)

    def test_member_gates_pending_has_its_own_exit_code_and_wording(self):
        self.fake([row(9, "11", "lint", status="in_progress", concl="")])
        rc, err = self.through_member_gates()
        self.assertEqual(rc, SL.SATELLITE_PENDING_RC)
        self.assertIn("pending by gate satellites", err)

    def test_member_gates_passes_with_a_pre_existing_red(self):
        self.stack("r1", "reftip", "BT", "2026-12-19T10:00:00")
        self.fake([row(9, "11", "lint")], {("11", "reftip"): ["failure"]})
        with mock.patch.object(SL, "reconcile_merged"), mock.patch.object(SL, "live_main", return_value="basesha"), \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(SL.member_gates(self.st), [])


class NoVerdict(unittest.TestCase):
    """#352: a satellite that concluded without a pass or a failure holds --land, it never lands as green."""
    stack, fake, gate, through_member_gates = Sat.stack, Sat.fake, Sat.gate, Sat.through_member_gates

    def setUp(self):
        Sat.setUp(self)
        fake_ledger(self, SL)
        self.stack("r1", "reftip", "BT", "2026-12-19T10:00:00")

    def concluded(self, *runs):
        """gate() over one workflow's runs at the tip, `runs` = (run id, status, conclusion)."""
        SL._SATELLITE_MEMO.clear()
        self.fake([row(rid, "11", "sweep", status=status, concl=concl) for rid, status, concl in runs],
                  {("11", "reftip"): ["success"]})
        return self.gate()

    def test_a_cancelled_run_with_no_newer_run_holds_the_land_with_a_named_reason(self):
        self.concluded((9, "completed", "cancelled"))
        rc, err = self.through_member_gates()
        self.assertEqual(rc, SL.SATELLITE_HELD_RC)
        self.assertIn("pending by gate satellites: satellite sweep concluded cancelled with no newer run at the tip: "
                      "no verdict, re-run it: https://x/runs/9", err)

    def test_a_superseded_run_is_read_through_to_the_newer_run(self):
        old = (9, "completed", "cancelled")
        for newer, want in (((10, "completed", "success"), (None, False)), ((10, "in_progress", ""), ("satellites", True)),
                            ((10, "completed", "failure"), ("satellites", False))):
            for runs in ((old, newer), (newer, old)):      # the API's order does not matter
                (gate, why, transient), _ = self.concluded(*runs)
                self.assertEqual((gate, transient), want, runs)
                self.assertNotIn("cancelled", why)
        (gate, why, _), _ = self.concluded((9, "completed", "success"), (10, "completed", "cancelled"))
        self.assertIn("runs/10", why)

    def test_failure_and_timed_out_still_refuse_as_a_regression(self):
        for concl in ("failure", "timed_out"):
            (gate, why, transient), _ = self.concluded((9, "completed", concl))
            self.assertEqual((gate, transient), ("satellites", False), concl)
            self.assertIn("red on tip, green on base", why)

    def test_only_an_explicit_passing_conclusion_passes(self):
        for concl in ("success", "neutral", "skipped"):
            self.assertEqual(self.concluded((9, "completed", concl))[0], (None, "", False), concl)

    def test_every_other_conclusion_is_no_verdict(self):
        for concl, word in (("action_required", "action_required"), ("stale", "stale"),
                            ("startup_failure", "startup_failure"), ("", "without a conclusion"),
                            ("something_new", "something_new")):
            (gate, why, transient), _ = self.concluded((9, "completed", concl))
            self.assertEqual((gate, transient), ("satellites", True), concl)
            self.assertIn(f"concluded {word}", why)

    def test_a_no_verdict_hold_is_re_read_so_a_re_run_releases_it(self):
        (gate, _, transient), _ = self.concluded((9, "completed", "cancelled"))
        self.assertEqual((gate, transient), ("satellites", True))
        self.fake([row(9, "11", "sweep", concl="success")])
        self.assertIsNone(self.gate()[0][0])

    def unfinished(self, status, age_s):
        SL._SATELLITE_MEMO.clear()
        self.fake([row(9, "11", "sweep", status=status, concl="", started=ts(age_s))])

    def test_an_unfinished_run_past_the_age_holds_the_land_with_a_named_reason(self):
        for status in ("queued", "in_progress"):
            self.unfinished(status, SL.SATELLITE_MAX_AGE_S + 60)     # age is measured from run_started_at
            rc, err = self.through_member_gates()
            self.assertEqual(rc, SL.SATELLITE_HELD_RC, status)
            self.assertIn(f"pending by gate satellites: satellite sweep is still {status} after "
                          f"{SL.SATELLITE_MAX_AGE_S:g}s: no verdict, cancel and re-run it: https://x/runs/9", err)
        self.assertIn("run_started_at", SL.SATELLITE_RUN_JQ)

    def test_a_passing_re_run_releases_a_run_held_past_the_age(self):
        self.unfinished("in_progress", SL.SATELLITE_MAX_AGE_S + 60)
        self.assertEqual(self.through_member_gates()[0], SL.SATELLITE_HELD_RC)
        self.fake([row(9, "11", "sweep", concl="success")])
        self.assertEqual(self.gate()[0], (None, "", False))

    def test_an_unfinished_run_under_the_age_is_still_pending(self):
        self.unfinished("in_progress", SL.SATELLITE_MAX_AGE_S - 600)
        rc, err = self.through_member_gates()
        self.assertEqual(rc, SL.SATELLITE_PENDING_RC)
        self.assertIn("satellite sweep is in_progress", err)

    def test_a_held_land_says_so_on_the_members_it_would_have_merged(self):
        self.st["prs"] = [{"pr": 1, "head": "1" * 40}, {"pr": 2, "head": "2" * 40}]
        self.concluded((9, "completed", "cancelled"))
        with mock.patch.object(SL, "stack_status_now", return_value=("success", "in stack cur: CI passed")), \
                mock.patch.object(SL, "post_stack_status") as post, mock.patch.object(SL, "earlier_refusal",
                return_value=(None, "", {}, False)), mock.patch.object(SL, "findings_gates", return_value={}), \
                mock.patch.object(SL, "member_refusal", return_value=(None, "", {}, False)):
            self.through_member_gates()
        self.assertEqual([c.args[:4] for c in post.call_args_list],
                         [(n, str(n) * 40, "pending", "in stack cur: held, no satellite verdict: sweep cancelled")
                          for n in (1, 2)])


def job_log(test_id, location, detail=""):
    name = test_id.split("::")[-1]
    return "\n".join(["=================================== FAILURES ===================================",
                      f"__________________________________ {name} __________________________________",
                      f"{location}:12: AssertionError", detail,
                      "=========================== short test summary info ============================",
                      f"FAILED {test_id} - assert False", "============================== 1 failed in 1.0s ===",
                      "Post job cleanup."])


PIP = "repo_tests/pip_ignore_scope_test.py::test_an_exclusion_never_sits_below_its_own_manifest_floor"


class PartialSatellite(unittest.TestCase):
    """#347: a satellite red only on the culprit's failures does not refuse --partial."""
    FILES = {1: {"constraints/shared.txt"}, 2: {"a.py"}, 3: {"b.py"}}
    stack, fake, gate = Sat.stack, Sat.fake, Sat.gate

    def setUp(self):
        Sat.setUp(self)
        self.st.update(prs=[{"pr": n, "head": "h"} for n in (1, 2, 3)], landed=[], branch="stack/cur")
        self.stack("r1", "reftip", "BT", "2026-12-19T10:00:00")
        self.main_jobs = [{"name": "python-shard (2)", "who": {1: ["constraints/shared.txt"]}, "ids": [PIP]}]

    def sat(self, log):
        self.fake([row(9, "11", "coverage")], {("11", "reftip"): ["success"]})
        for name, value in (("jobs_of_run", [("7", "coverage", "failure")]), ("fetch_job_log", (0, log)),
                            ("member_files", self.FILES), ("tip_files", set().union(*self.FILES.values())),
                            ("tip_defines", None), ("tip_reach", None)):
            p = mock.patch.object(SL, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def partial(self):
        """land_partial of culprit #1 through the real member gates: (PRs merged, stderr, exit code)."""
        merged, err, code = [], io.StringIO(), 0

        def land(st, member, **kw):
            st["landed"].append(member["pr"])
            merged.append(member["pr"])
        with mock.patch.object(SL, "inflight_clash", return_value={}), mock.patch.object(SL, "live_main", return_value="basesha"), \
                mock.patch.object(SL, "earlier_refusal", return_value=(None, "", {}, False)), \
                mock.patch.object(SL, "findings_gates", return_value={}), \
                mock.patch.object(SL, "member_refusal", return_value=(None, "", {}, False)), \
                mock.patch.object(SL, "freeze_heads"), mock.patch.object(SL, "land_one", side_effect=land), \
                mock.patch.object(SL, "restore_labels", return_value=([], [])), \
                mock.patch.object(SL, "eject_red", return_value=[]), mock.patch.object(SL, "finish_partial"), \
                mock.patch.object(SL, "land_report", return_value=0), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            try:
                SL.land_partial(self.st, [1], [2, 3], self.main_jobs)
            except SystemExit as e:
                code = e.code
        return merged, err.getvalue(), code

    def test_a_satellite_naming_the_culprits_file_lets_the_rest_land(self):
        self.sat(job_log("repo_tests/other_test.py::test_other", "repo_tests/other_test.py", "E constraints/shared.txt"))
        merged, err, code = self.partial()
        self.assertEqual((merged, code), ([2, 3], 0), err)
        self.assertIn("attributed to culprit(s) #1", err)

    def test_a_satellite_failing_on_a_test_the_main_run_attributed_lets_the_rest_land(self):
        self.sat(job_log(PIP, "repo_tests/pip_ignore_scope_test.py"))
        merged, err, code = self.partial()
        self.assertEqual((merged, code), ([2, 3], 0), err)

    def test_a_satellite_failure_naming_no_culprit_still_refuses_with_its_signature(self):
        self.sat(job_log("repo_tests/new_test.py::test_new", "repo_tests/new_test.py"))
        merged, err, code = self.partial()
        self.assertEqual((merged, code), ([], 1))
        self.assertIn("refused by gate satellites", err)
        self.assertIn("unattributed: coverage [failure]: repo_tests/new_test.py::test_new", err)

    def test_a_satellite_naming_a_member_that_is_no_culprit_refuses_even_on_a_known_test_id(self):
        self.sat(job_log(PIP, "repo_tests/pip_ignore_scope_test.py", "E a.py"))
        merged, _, code = self.partial()
        self.assertEqual((merged, code), ([], 1))

    def test_a_guard_id_owner_that_is_no_culprit_refuses_even_on_a_known_test_id(self):
        case = {"name": "test_x", "who": {}, "slug": {2: ["x_guard.py"]}}
        job = {"conclusion": "failure", "gap": "", "cases": [case], "ids": [PIP], "reported": 1}
        self.assertIsNone(SL.satellite_job_owners(job, [1], {PIP}))
        self.assertEqual(SL.satellite_job_owners(job, [1, 2], {PIP}), {1, 2})

    def two_jobs(self, report_log):
        """A satellite whose `report` job needs the failed `coverage` job, per the workflow at the tip."""
        self.sat("")
        logs = {"7": job_log(PIP, "repo_tests/pip_ignore_scope_test.py"), "8": report_log}
        SL.jobs_of_run.return_value = [("7", "coverage", "failure"), ("8", "report", "failure")]
        SL.fetch_job_log.side_effect = lambda jid: (0, logs[jid])
        graph = "jobs:\n  coverage: {}\n  report: {needs: coverage, if: always()}\n"
        SL.git.side_effect = lambda *a, **k: (0, graph, "") if a[0] == "show" else (1, "", "")

    def test_a_job_whose_need_failed_is_still_read(self):
        self.two_jobs(job_log("repo_tests/new_test.py::test_new", "repo_tests/new_test.py"))
        merged, err, code = self.partial()
        self.assertEqual((merged, code), ([], 1))
        self.assertIn("unattributed: report [failure]", err)

    def test_an_upstream_only_gate_job_is_skipped(self):
        self.two_jobs("##[error]upstream failed: coverage ended 'failure'\nPost job cleanup.")
        merged, err, code = self.partial()
        self.assertEqual((merged, code), ([2, 3], 0), err)

    def test_an_excused_verdict_is_not_memoised_for_a_plain_land(self):
        self.sat(job_log(PIP, "repo_tests/pip_ignore_scope_test.py"))
        self.partial()
        self.assertEqual(self.gate()[0][0], "satellites")

if __name__ == "__main__":
    unittest.main()
