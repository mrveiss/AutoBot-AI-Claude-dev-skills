"""pr-coordinator #86: a dependabot PR gets ci:full BEFORE the first dispatch (ci.yml holds its suite otherwise);
a failed label add refuses the dispatch; other authors and an already-labelled PR are untouched."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_dependabot", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_dependabot", loader))
loader.exec_module(PC)
HEAD, BASE = "a" * 40, "b" * 40


def mkpr(author="dependabot", labels=("land-next",)):
    return {"number": 9, "headRefName": "dependabot/pip/x", "headRefOid": HEAD, "mergeable": "MERGEABLE", "owner": "o",
            "author": {"login": author}, "labels": {"nodes": [{"name": n} for n in labels]}}


class CiFull(unittest.TestCase):
    def setUp(self):
        self.events, self.label_rc = [], 0
        for name, val in (("sh_rc", self.sh_rc), ("base_is_ancestor", lambda *a: True),
                          ("pace_take", lambda *a, **k: True), ("yields_to_priority", lambda n: False),
                          ("tier_args", lambda *a: []), ("DRY", False)):
            patch = mock.patch.object(PC, name, val)
            patch.start()
            self.addCleanup(patch.stop)

    def sh_rc(self, *a):
        if "--add-label" in a:
            self.events.append("label")
            return self.label_rc, "", "boom"
        if any("/dispatches" in x for x in a):
            self.events.append("dispatch")
        return 0, "", ""

    def dispatch(self, p):
        return PC.dispatch_workflow(9, p, "ci.yml", "dependabot/pip/x", "k", BASE, "", {}, [], [])

    def test_label_is_added_before_the_first_dispatch_and_only_once(self):
        p = mkpr()
        self.assertEqual(self.dispatch(p), "ok")
        self.assertEqual(self.dispatch(p), "ok")
        self.assertEqual(self.events, ["label", "dispatch", "dispatch"])

    def test_every_dependabot_login_form_is_recognised(self):
        for login in ("dependabot", "app/dependabot", "dependabot[bot]"):
            self.events.clear()
            self.dispatch(mkpr(login))
            self.assertEqual(self.events[0], "label", login)

    def test_failed_label_add_refuses_the_dispatch(self):
        self.label_rc, att = 1, []
        res = PC.dispatch_workflow(9, mkpr(), "ci.yml", "dependabot/pip/x", "k", BASE, "", {}, [], att)
        self.assertEqual(res, "ci-full-label")
        self.assertEqual(self.events, ["label"])
        self.assertEqual(att[0]["kind"], "gh-failed")

    def test_only_the_suite_dispatch_adds_the_label(self):
        for wf in PC.META_WORKFLOWS + (PC.FINDINGS_WORKFLOW,):
            self.events.clear()
            PC.dispatch_workflow(9, mkpr(), wf, "dependabot/pip/x", "k", BASE, "", {}, [], [])
            self.assertEqual(self.events, ["dispatch"], wf)
        self.assertEqual(PC.dispatch_gate(9, mkpr(), BASE, {}, [], []), "")
        self.assertEqual(self.events, ["dispatch"])   # the shared gate never labels

    def test_one_failed_label_gives_one_page_through_dispatch_ci(self):
        self.label_rc, att, log = 1, [], []
        p = {**mkpr(), "baseRefName": "main", "title": "t", "body": "b", "isCrossRepository": False, "alive": "a"}
        with mock.patch.object(PC, "PER_PR_CI", True), mock.patch.object(PC, "dispatch_enabled", return_value=True), \
                mock.patch.object(PC, "cutover_state", return_value=True), \
                mock.patch.object(PC, "dispatch_ref", return_value="dependabot/pip/x"), \
                mock.patch.object(PC, "merge_base", return_value=BASE), \
                mock.patch.object(PC, "dispatched_runs", return_value=[]), \
                mock.patch.object(PC, "sh", return_value=HEAD):
            PC.TICK.clear()
            PC.dispatch_ci(9, p, {}, log, att)
        self.assertEqual([a["kind"] for a in att], ["gh-failed"])
        self.assertEqual(self.events, ["label"])

    def test_other_author_or_already_labelled_is_untouched(self):
        self.dispatch(mkpr("mrveiss"))
        self.dispatch(mkpr(labels=("land-next", PC.CI_FULL_LABEL)))
        self.assertEqual(self.events, ["dispatch", "dispatch"])


if __name__ == "__main__":
    unittest.main()
