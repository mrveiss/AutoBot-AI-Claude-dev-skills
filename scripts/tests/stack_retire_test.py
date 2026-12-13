"""#183: stack-land retires its own stack/* branches (non-green run, rebuild, failed pre-check), tips recorded first."""
import importlib.machinery, importlib.util, json, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_retire", "stack-land")


def stack(sid="s", prs=(1, 2), **kw):
    return {"id": sid, "branch": f"stack/{sid}", "tip": "a" * 40, "run_id": 7, "landed": [],
            "prs": [{"pr": n} for n in prs], **kw}


class Retire(unittest.TestCase):
    def setUp(self):
        self.remote, self.events, self.rc = {"stack/s": "a" * 40}, [], {}
        patches = [mock.patch.object(SL, "git", side_effect=self.git),
                   mock.patch.object(SL, "save", side_effect=lambda st: self.events.append(("save", dict(st))))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def git(self, *a, **k):
        if a[0] == "ls-remote":
            br = a[-1].replace("refs/heads/", "")
            return (0, f"{self.remote[br]}\t{a[-1]}" if br in self.remote else "", "")
        if a[:2] == ("push", "origin") and "--delete" in a:
            self.events.append(("delete", a[-1]))
            return self.rc.get(a[-1], (0, "", ""))
        return (0, "", "")

    def test_red_run_records_the_tip_before_deleting(self):
        st = stack()
        self.assertEqual(SL.retire_if_concluded(st, "completed", "failure"), [])
        kinds = [e[0] for e in self.events]
        self.assertEqual(kinds, ["save", "delete"])
        self.assertEqual(self.events[0][1]["retired"]["tips"], {"stack/s": "a" * 40})
        self.assertEqual(self.events[1], ("delete", "stack/s"))

    def test_cancelled_run_is_non_green_too(self):
        SL.retire_if_concluded(stack(), "completed", "cancelled")
        self.assertIn(("delete", "stack/s"), self.events)

    def test_queued_or_in_progress_run_is_never_deleted(self):
        for status in ("queued", "in_progress", "waiting"):
            self.assertEqual(SL.retire_if_concluded(stack(), status, ""), [])
        self.assertEqual(self.events, [])

    def test_green_run_keeps_the_branch_for_land(self):
        SL.retire_if_concluded(stack(), "completed", "success")
        self.assertEqual(self.events, [])

    def test_bisecting_stack_keeps_its_branch(self):
        SL.retire_if_concluded(stack(bisect={"probes": {}}), "completed", "failure")
        self.assertEqual(self.events, [])

    def test_already_retired_is_not_retired_twice(self):
        SL.retire_if_concluded(stack(retired={"tips": {}}), "completed", "failure")
        self.assertEqual(self.events, [])

    def test_failed_delete_is_a_named_warning(self):
        self.rc = {"stack/s": (1, "", "permission denied")}
        warn = SL.retire_if_concluded(stack(), "completed", "failure")
        self.assertEqual(len(warn), 1)
        self.assertTrue(warn[0].startswith("stack/s: permission denied"))

    def test_a_moved_branch_is_not_ours_and_is_left_alone(self):
        self.remote["stack/s"] = "b" * 40
        warn = SL.retire_if_concluded(stack(), "completed", "failure")
        self.assertNotIn(("delete", "stack/s"), self.events)
        self.assertIn("left alone", warn[0])

    def test_a_branch_outside_stack_prefix_is_never_deleted(self):
        self.remote["feature/x"] = "a" * 40
        warn = SL.retire_branches(stack(), {"feature/x": "a" * 40}, "test")
        self.assertNotIn(("delete", "feature/x"), self.events)
        self.assertEqual(len(warn), 1)

    def test_an_already_gone_branch_is_not_a_failure(self):
        self.remote.clear()
        self.assertEqual(SL.retire_if_concluded(stack(), "completed", "failure"), [])
        self.assertNotIn(("delete", "stack/s"), self.events)

    def test_probes_are_retired_with_their_recorded_tips(self):
        st = stack(bisect={"probes": {"1": {"branch": "stack/s-p1", "tip": "c" * 40}}})
        self.remote["stack/s-p1"] = "c" * 40
        SL.retire_branches(st, SL.stack_tips(st), "split finished")
        self.assertEqual([e[1] for e in self.events if e[0] == "delete"], ["stack/s", "stack/s-p1"])
        self.assertEqual(self.events[0][1]["retired"]["tips"]["stack/s-p1"], "c" * 40)


class Supersede(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.retired, self.run = [], {}
        for p in (mock.patch.object(SL, "STATE", Path(self.tmp.name)),
                  mock.patch.object(SL, "run_info", side_effect=self.info),
                  mock.patch.object(SL, "retire_branches", side_effect=self.record)):
            p.start()
            self.addCleanup(p.stop)

    def info(self, st):
        return self.run.get(st["id"], ("completed", "failure", "", ""))

    def record(self, st, tips, reason):
        self.retired.append((st["id"], reason))
        return []

    def put(self, st):
        (Path(self.tmp.name) / f"{st['id']}.json").write_text(json.dumps(st), encoding="utf-8")

    def test_older_stack_with_a_shared_pr_is_retired(self):
        self.put(stack("old", (1, 9)))
        SL.supersede_older(stack("new", (1, 2)))
        self.assertEqual(self.retired, [("old", "superseded by stack new")])

    def test_disjoint_pr_sets_are_left_alone(self):
        self.put(stack("old", (8, 9)))
        SL.supersede_older(stack("new", (1, 2)))
        self.assertEqual(self.retired, [])

    def test_a_run_still_in_progress_is_never_retired(self):
        self.put(stack("old", (1,)))
        self.run["old"] = ("in_progress", "", "", "")
        SL.supersede_older(stack("new", (1,)))
        self.assertEqual(self.retired, [])

    def test_landed_retired_bisecting_and_undispatched_stacks_are_skipped(self):
        self.put(stack("a", (1,), landed=[1]))
        self.put(stack("b", (1,), retired={"tips": {}}))
        self.put(stack("c", (1,), bisect={"probes": {}}))
        self.put(stack("d", (1,), run_id=None))
        SL.supersede_older(stack("new", (1,)))
        self.assertEqual(self.retired, [])

    def test_the_new_stack_never_retires_itself(self):
        self.put(stack("new", (1,)))
        SL.supersede_older(stack("new", (1,)))
        self.assertEqual(self.retired, [])
