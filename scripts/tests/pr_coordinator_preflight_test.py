"""Pre-flight mode of scripts/pr-coordinator (#98, owner 2026-12-08, AutoBot-AI#22911): a PR dispatched at
tier=preflight is judged on the allowlist only (the full-suite gate contexts fail closed, red by design), never reaches
safe-merge, and a PR labelled ci-red is not re-admitted until its head changes."""
import importlib.machinery, importlib.util, json, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_pf", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_pf", loader))
loader.exec_module(PC)
PC.PER_PR_CI = True   # these tests drive the per-PR CI paths: switch on (owner 2026-12-09 default is off)

HEAD = "abcdef0123456"
GATES = ("python-suite", "smoke-test", "backend-gate")


def ok(name):
    return (1, name, "completed", "success")


def run(name, concl):
    return {"name": name, "conclusion": concl, "status": "COMPLETED", "startedAt": "2026-12-08T01:00:00Z"}


def pr(contexts):
    return {"number": 7, "headRefOid": HEAD, "isDraft": False,
            "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": contexts}}}}]}}


class Allowlist(unittest.TestCase):
    def test_green_when_every_allowlisted_context_is_green(self):
        rows = [ok(n) for n in PC.PREFLIGHT_ALLOW] + [(9, g, "completed", "failure") for g in GATES]
        self.assertEqual(PC.preflight_failures(rows), [])

    def test_missing_pending_red_and_skipped_are_named(self):
        rows = [(1, "short-check", "in_progress", ""), (2, "code-quality", "completed", "failure"),
                (3, "No commit trailers", "completed", "skipped")]
        self.assertEqual(PC.preflight_failures(rows), [
            "short-check:pending", "code-quality:failure", "No commit trailers:missing",
            "No open blocks-merge issues reference this PR:missing"])

    def test_ci_state_ignores_fail_closed_gates_only_under_preflight(self):
        ctx = [run("short-check", "SUCCESS")] + [run(g, "FAILURE") for g in GATES]
        self.assertEqual(PC.ci_state(pr(ctx))[0], sorted(GATES))
        self.assertEqual(PC.ci_state(pr(ctx), PC.PREFLIGHT_ALLOW)[0], [])
        ctx.append(run("code-quality", "FAILURE"))
        self.assertEqual(PC.ci_state(pr(ctx), PC.PREFLIGHT_ALLOW)[0], ["code-quality"])


class SlotPhase(unittest.TestCase):
    def setUp(self):
        self.p, self.seen, self.log, self.att, self.merged = pr([]), {}, [], [], []
        self.rows = []
        patches = [mock.patch.object(PC, "PREFLIGHT", True), mock.patch.object(PC, "dispatch_ci", return_value=True),
                   mock.patch.object(PC, "_recheck_step", return_value=False),
                   mock.patch.object(PC, "sh", side_effect=self.fake_sh),
                   mock.patch.object(PC, "head_check_rows", side_effect=lambda h: self.rows),
                   mock.patch.object(PC, "start_ci_or_report", side_effect=lambda *a: self.log.append("report"))]
        for x in patches:
            x.start()
            self.addCleanup(x.stop)
        self.seen[f"7:preflight:{HEAD}"] = 1

    def fake_sh(self, *a, **k):
        if a and str(a[0]).endswith("safe-merge"):
            self.merged.append(a)
        if a and str(a[0]).endswith("ci-gate"):
            raise AssertionError("ci-gate reads the fail-closed gates: must not run for a pre-flight head")
        return ""

    def phase(self):
        return PC.slot_ci_phase(7, self.p, False, self.seen, self.log, self.att)

    def test_green_means_the_preflight_jobs_succeeded_at_head(self):
        self.rows = [ok(n) for n in PC.PREFLIGHT_ALLOW] + [(9, g, "completed", "failure") for g in GATES]
        self.assertFalse(self.phase())            # False = the tick moves on to the landing step

    def test_red_or_pending_preflight_job_ends_the_tick(self):
        self.rows = [ok("short-check"), (2, "code-quality", "completed", "failure")]
        self.assertTrue(self.phase())
        self.rows = [(1, "short-check", "in_progress", "")]
        self.assertTrue(self.phase())

    def test_without_the_marker_the_full_gate_decides(self):
        self.seen.clear()
        with mock.patch.object(PC, "sh", side_effect=lambda *a, **k: "GREEN" if str(a[0]).endswith("ci-gate") else ""):
            self.assertFalse(self.phase())

    def test_preflight_green_pr_never_reaches_safe_merge(self):
        with mock.patch.object(PC, "slot_land_phase", side_effect=AssertionError("must not land here")):
            self.rows = [ok(n) for n in PC.PREFLIGHT_ALLOW]
            with mock.patch.object(PC, "proof_blocked", return_value=False), \
                    mock.patch.object(PC, "review_gate_blocked", return_value=False), \
                    mock.patch.object(PC, "preboard_advisory"), mock.patch.object(PC, "LOW_QUOTA", True):
                self.p["awaiting"] = False
                PC._land_slot(7, self.p, [], set(), None, self.seen, self.log, self.att)
        self.assertEqual(self.merged, [])
        self.assertTrue(any("ready for the stack" in l for l in self.log))


class Marker(unittest.TestCase):
    def setUp(self):
        gate = mock.patch.object(PC, "dispatch_gate", return_value="")   # gate: behind_gate_test
        gate.start()
        self.addCleanup(gate.stop)

    def test_dispatch_with_tier_input_records_the_marker(self):
        PC._TIER_DECLARED.clear()
        seen, p = {}, {"headRefOid": HEAD}
        out = json.dumps({"workflow_run_id": 5})
        with mock.patch.object(PC, "PREFLIGHT", True), mock.patch.object(PC, "DRY", False), \
                mock.patch.object(PC, "tier_declared", return_value=True), \
                mock.patch.object(PC, "sh_rc", return_value=(0, out, "")) as m:
            self.assertEqual(PC.dispatch_workflow(7, p, "ci.yml", "main", "k", "b", "", seen, [], []), "ok")
        self.assertIn(f"7:preflight:{HEAD}", seen)
        self.assertIn("inputs[tier]=preflight", m.call_args[0])
        with mock.patch.object(PC, "PREFLIGHT", True):
            self.assertTrue(PC.preflight_on({"number": 7, "headRefOid": HEAD}, seen))
        with mock.patch.object(PC, "PREFLIGHT", False):
            self.assertFalse(PC.preflight_on({"number": 7, "headRefOid": HEAD}, seen))   # mode off: marker is inert

    def test_full_suite_dispatch_records_no_marker(self):
        seen = {}
        with mock.patch.object(PC, "DRY", False), mock.patch.object(PC, "sh_rc", return_value=(0, "{}", "")):
            PC.dispatch_workflow(7, {"headRefOid": HEAD}, "ci.yml", "main", "k", "b", "", seen, [], [])
        self.assertNotIn(f"7:preflight:{HEAD}", seen)


class CiRed(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "ci-red.json"
        self.calls = []
        m = mock.patch.object(PC, "sh_rc", side_effect=lambda *a: (self.calls.append(a), (0, "", ""))[1])
        m.start()
        self.addCleanup(m.stop)
        self.addCleanup(setattr, PC, "DRY", PC.DRY)
        PC.DRY = False

    def p(self, head, label=True):
        return {"number": 7, "headRefOid": head, "labels": {"nodes": [{"name": "ci-red"}] if label else []}}

    def test_unlabelled_pr_is_unaffected(self):
        self.assertEqual(PC.ci_red_why(self.p(HEAD, False), self.path), "")

    def test_recorded_head_keeps_the_pr_out_of_the_slots(self):
        self.path.write_text(json.dumps({"7": HEAD}), encoding="utf-8")
        self.assertIn("no slot until a new head", PC.ci_red_why(self.p(HEAD), self.path))
        self.assertEqual(self.calls, [])

    def test_label_without_a_record_is_recorded_and_barred(self):
        self.assertIn("ci-red", PC.ci_red_why(self.p(HEAD), self.path))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"7": HEAD})

    def test_new_head_removes_the_label_and_the_record(self):
        self.path.write_text(json.dumps({"7": HEAD}), encoding="utf-8")
        self.assertEqual(PC.ci_red_why(self.p("f" * 13), self.path), "")
        self.assertEqual(self.calls, [("gh", "pr", "edit", "7", "--repo", PC.REPO, "--remove-label", "ci-red")])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {})

    def test_label_that_cannot_be_removed_stays_barred(self):
        self.path.write_text(json.dumps({"7": HEAD}), encoding="utf-8")
        with mock.patch.object(PC, "sh_rc", return_value=(1, "", "denied")):
            self.assertIn("could not be removed", PC.ci_red_why(self.p("f" * 13), self.path))

    def test_garbage_record_reads_as_empty(self):
        for text in ("{", "[1, 2]", '"x"', "null", '{"7": 5, "8": null}'):
            self.path.write_text(text, encoding="utf-8")
            self.assertEqual(PC.ci_red_read(self.path), {}, text)
        self.assertEqual(PC.ci_red_read(self.path.with_name("absent.json")), {})

    def test_garbage_record_is_rewritten_by_the_next_update(self):
        self.path.write_text("[1]", encoding="utf-8")
        PC.ci_red_record(7, HEAD, self.path)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"7": HEAD})

    def test_concurrent_writers_never_lose_an_update(self):
        import threading
        ts = [threading.Thread(target=lambda i=i: [PC.ci_red_record(i * 100 + j, HEAD, self.path) for j in range(15)])
              for i in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(json.loads(self.path.read_text(encoding="utf-8"))), 90)

    def test_prune_drops_the_records_of_prs_that_are_not_open(self):
        self.path.write_text(json.dumps({"7": HEAD, "8": HEAD, "x": HEAD}), encoding="utf-8")
        self.assertEqual(PC.ci_red_prune({7, 9}, self.path), {"7": HEAD})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"7": HEAD})

    def test_housekeeping_prunes_seen_and_the_record_in_one_call(self):
        self.addCleanup(setattr, PC, "STATE", PC.STATE)
        PC.STATE = self.path.parent
        self.path.write_text(json.dumps({"7": HEAD, "8": HEAD}), encoding="utf-8")
        seen = {"7:dispatch:x": {"ts": 1}}
        PC.housekeeping(seen, {7})
        self.assertEqual((seen, PC.ci_red_read(self.path)), ({}, {"7": HEAD}))

    def test_dry_tick_never_writes_the_record(self):
        PC.DRY = True
        self.assertIn("ci-red", PC.ci_red_why(self.p(HEAD), self.path))
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
