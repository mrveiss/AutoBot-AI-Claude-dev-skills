"""#348: a running stack is visible per PR. The dispatch carries `stack_prs` (only when ci.yml declares it) and every
member head gets an informational `stack-ci` status: pending, success/failure, retired, deferred. gh is faked."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_status", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_status", loader))
loader.exec_module(SL)

H1, H2, H3 = "1" * 40, "2" * 40, "3" * 40
DECLARED = "on:\n  workflow_dispatch:\n    inputs:\n      stack_prs: {required: false}\n"
UNDECLARED = "on:\n  workflow_dispatch:\n    inputs:\n      ours: {required: false}\n"


class GH:
    """gh_api: records dispatch and status posts, serves each head's latest stack-ci status."""
    def __init__(self):
        self.posts, self.now, self.dispatches, self.fail_posts, self.reject = [], {}, [], False, ""
        self.satellite, self.satellite_rc = "success", 0      # the one satellite run at the tip, and its read
        self.status, self.started = "completed", ""

    def __call__(self, path, *extra):
        if "/actions/runs?" in path:
            return self.satellite_rc, f"7\t11\tsweep\tsweep.yml\t{self.status}\t{self.satellite}\tu\t{self.started}", ""
        fields = dict(x.split("=", 1) for x in extra if "=" in x and not x.startswith("."))
        if "/statuses/" in path:
            if self.fail_posts:
                return 1, "", "HTTP 403"
            head = path.rsplit("/", 1)[1]
            self.posts.append((head, fields))
            self.now[head] = (fields["state"], fields["description"])
            return 0, "{}", ""
        if "/status?" in path:
            head = path.split("/commits/")[1].split("/")[0]
            return 0, "\t".join(self.now.get(head, ())), ""
        if path.endswith("/dispatches"):
            self.dispatches.append(fields)
            if self.reject and f"inputs[{self.reject}]" in fields:
                return 1, "", f'HTTP 422: Unexpected inputs provided: ["{self.reject}"]'
            return 0, '{"workflow_run_id": 9}', ""
        raise AssertionError(path)


class Base(unittest.TestCase):
    def setUp(self):
        self.gh, self.workflow, self.err = GH(), DECLARED, io.StringIO()
        self.patch("gh_api", self.gh)
        SL._SATELLITE_MEMO.clear()
        self.addCleanup(SL._SATELLITE_MEMO.clear)
        self.patch("git", lambda *a, **k: (0, self.workflow, ""))
        for ctx in (contextlib.redirect_stderr(self.err), contextlib.redirect_stdout(io.StringIO())):
            ctx.__enter__()
            self.addCleanup(ctx.__exit__, None, None, None)

    def patch(self, name, value):
        p = mock.patch.object(SL, name, value)
        p.start()
        self.addCleanup(p.stop)

    def state(self, **kw):
        return {"id": "s1", "run_id": 9, "tip": "t", "base": "b", "branch": "stack/s1", "ours": False, "landed": [],
                "prs": [{"pr": 1, "head": H1}, {"pr": 2, "head": H2}]} | kw

    def states(self):
        return [(h, f["state"], f["description"]) for h, f in self.gh.posts]


class Dispatch(Base):
    def test_the_payload_lists_the_members_when_ci_declares_the_input(self):
        self.assertEqual(SL.dispatch_stack("s1", "t", "b", prs=[1, 2]), 9)
        self.assertEqual(self.gh.dispatches[0]["inputs[stack_prs]"], "1 2")

    def test_an_undeclared_input_is_not_sent(self):
        self.workflow = UNDECLARED
        SL.dispatch_stack("s1", "t", "b", prs=[1, 2])
        self.assertNotIn("inputs[stack_prs]", self.gh.dispatches[0])

    def test_an_unreadable_workflow_sends_no_input(self):
        self.patch("git", lambda *a, **k: (128, "", "bad object"))
        SL.dispatch_stack("s1", "t", "b", prs=[1])
        self.assertNotIn("inputs[stack_prs]", self.gh.dispatches[0])

    def test_a_422_naming_the_input_retries_without_it_only(self):
        self.gh.reject = "stack_prs"
        self.assertEqual(SL.dispatch_stack("s1", "t", "b", prs=[1]), 9)
        self.assertNotIn("inputs[stack_prs]", self.gh.dispatches[1])
        self.assertIn("inputs[ours]", self.gh.dispatches[1])

    def build(self):
        st = self.state(run_id=None)
        for s in st["prs"]:
            s.update(merge_sha="m" * 40, tree="t" * 40)
        for name, value in (("vet_new_stack", None), ("gate_precheck", True), ("claim_stack", {}),
                            ("dispatch_metadata", []), ("save", None), ("write_live", True), ("supersede_older", [])):
            self.patch(name, mock.Mock(return_value=value))
        return SL.finish_build(st, False)

    def test_a_build_marks_every_member_pending_with_the_run_url(self):
        self.assertEqual(self.build(), 0)
        self.assertEqual(self.states(), [(H1, "pending", "in stack s1: CI running"),
                                         (H2, "pending", "in stack s1: CI running")])
        self.assertEqual({f["context"] for _, f in self.gh.posts}, {"stack-ci"})
        self.assertEqual(self.gh.posts[0][1]["target_url"], f"https://github.com/{SL.REPO}/actions/runs/9")

    def test_a_status_post_failure_warns_and_the_build_goes_on(self):
        self.gh.fail_posts = True
        self.assertEqual(self.build(), 0)
        self.assertIn("warning: stack-ci status on #1 not posted", self.err.getvalue())

    def test_a_raising_gh_is_a_warning_too(self):
        self.patch("gh_api", mock.Mock(side_effect=SL.subprocess.TimeoutExpired("gh", 1)))
        SL.mark_dispatched(self.state(), self.state()["prs"], 9)
        self.assertIn("not posted", self.err.getvalue())


class Transitions(Base):
    def dispatched(self):
        st = self.state()
        SL.mark_dispatched(st, st["prs"], 9)
        self.gh.posts.clear()
        return st

    def test_completion_is_success_or_failure_once(self):
        for concl, state, word in (("success", "success", "passed"), ("timed_out", "failure", "failed")):
            st = self.dispatched()
            SL.mark_concluded(st, concl)
            SL.mark_concluded(st, concl)
            self.assertEqual(self.states(), [(h, state, f"in stack s1: CI {word}") for h in (H1, H2)])

    def test_a_green_run_with_a_satellite_without_a_verdict_is_held_not_passed(self):
        st = self.dispatched()
        self.gh.satellite = "cancelled"
        why = SL.mark_concluded(st, "success")
        SL.mark_concluded(st, "success")
        held = "in stack s1: held, no satellite verdict: sweep cancelled"
        self.assertEqual(self.states(), [(H1, "pending", held), (H2, "pending", held)])
        self.assertIn("concluded cancelled", why[0])
        self.gh.posts.clear()
        self.gh.satellite = "success"
        SL.mark_concluded(st, "success")
        self.assertEqual(self.states(), [(h, "success", "in stack s1: CI passed") for h in (H1, H2)])

    def test_unreadable_satellites_never_post_passed(self):
        st = self.dispatched()
        self.gh.satellite_rc = 1
        SL.mark_concluded(st, "success")
        self.assertEqual(self.states(), [])
        self.assertIn("unreadable", self.err.getvalue())

    def test_an_unfinished_or_red_re_run_never_reads_passed(self):
        st = self.dispatched()
        self.patch("reference_stack", mock.Mock(return_value=("r" * 40, False)))
        self.patch("base_conclusion", mock.Mock(return_value="success"))
        self.gh.satellite, self.gh.status = "", "in_progress"
        SL.mark_concluded(st, "success")
        held = "in stack s1: held, satellite pending: sweep in_progress"
        self.assertEqual(self.states(), [(H1, "pending", held), (H2, "pending", held)])
        self.gh.posts.clear()
        SL._SATELLITE_MEMO.clear()
        self.gh.satellite, self.gh.status = "failure", "completed"
        SL.mark_concluded(st, "success")
        self.assertEqual([(h, state) for h, state, _ in self.states()], [(H1, "failure"), (H2, "failure")])
        self.assertIn("satellite gate refused: satellite sweep red on tip", self.states()[0][2])

    def test_an_unfinished_run_past_the_age_never_posts_passed(self):
        st = self.dispatched()
        self.patch("reference_stack", mock.Mock(return_value=("r" * 40, False)))
        self.gh.satellite, self.gh.status, self.gh.started = "", "in_progress", "2000-01-01T00:00:00Z"
        why = SL.mark_concluded(st, "success")
        held = "in stack s1: held, no satellite verdict: sweep still in_progress"
        self.assertEqual(self.states(), [(H1, "pending", held), (H2, "pending", held)])
        self.assertIn("NO VERDICT: satellite sweep is still in_progress after", why[0])

    def test_status_names_a_satellite_without_a_verdict(self):
        st = self.dispatched()
        self.gh.satellite = "cancelled"
        for name, value in (("load", st), ("run_info", ("completed", "success", "t", "u")), ("run_is_ghost", False),
                            ("failing_jobs", []), ("untested_since", None), ("clear_untested", None),
                            ("retire_on_status", None)):
            self.patch(name, mock.Mock(return_value=value))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            SL.cmd_status("s1")
        self.assertIn("NO VERDICT: satellite sweep concluded cancelled", out.getvalue())

    def test_completion_never_overwrites_a_newer_stacks_status(self):
        st = self.dispatched()
        self.gh.now[H1] = ("pending", "in stack s2: CI running")
        SL.mark_concluded(st, "failure")
        self.assertEqual([h for h, _, _ in self.states()], [H2])

    def test_status_completion_posts_before_retiring(self):
        st = self.dispatched()
        order = []
        for name, value in (("load", st), ("run_info", ("completed", "success", "t", "u")), ("run_is_ghost", False),
                            ("failing_jobs", []), ("untested_since", None), ("clear_untested", None)):
            self.patch(name, mock.Mock(return_value=value))
        self.patch("mark_concluded", lambda *a: order.append("concluded"))
        self.patch("retire_on_status", lambda *a: order.append("retire"))
        self.assertEqual(SL.cmd_status("s1"), 0)
        self.assertEqual(order, ["concluded", "retire"])

    def test_retire_keeps_a_verdict_and_marks_a_pending_one_error(self):
        st = self.dispatched()
        self.gh.now[H1] = ("failure", "in stack s1: CI failed")

        def retire(s, tips, reason, **kw):
            s["retired"] = {"done": True}
            return []
        self.patch("retire_branches", retire)
        self.patch("release_live_if_ended", mock.Mock())
        self.patch("end_stack", mock.Mock(return_value=[]))
        SL.retire_stack(st, {}, "split --cleanup")
        self.assertEqual(self.states(), [(H1, "failure", "stack s1 retired"), (H2, "error", "stack s1 retired")])
        self.gh.posts.clear()
        SL.retire_stack(st, {}, "split --cleanup")
        self.assertEqual(self.states(), [])

    def test_a_landed_member_retires_green_and_a_foreign_status_stays(self):
        st = self.dispatched()
        st["landed"] = [1]
        self.gh.now[H2] = ("pending", "in stack s2: CI running")
        SL.mark_retired(st)
        self.assertEqual(self.states(), [(H1, "success", "stack s1 retired")])


class Deferred(Base):
    def plan(self, reason):
        for name, value in (("pr_facts", {"headRefOid": H3}), ("check_pr", []), ("defer_reason", reason)):
            self.patch(name, mock.Mock(return_value=value))
        SL.plan_prs([3], 8, inflight=[("x", {})])

    def build(self, reason, dry=False):
        def run(nums, mx, d, precheck, targeted, on, inflight, built):
            self.plan(reason)
            SL.die("build refused: no eligible PR")
        self.patch("run_build", run)
        with self.assertRaises(SystemExit):
            SL.cmd_build([3], 8, dry)

    def test_an_overlap_deferred_pr_says_why_even_when_the_build_refuses(self):
        self.build("shares web/a.ts with #7 of in-flight stack 20261223-1000; next stack after it concludes")
        self.assertEqual(self.states(), [(H3, "pending", "deferred: shares web/a.ts with #7 in stack 20261223-1000")])

    def test_a_dry_run_posts_nothing(self):
        self.build("shares a.py with #7 of red stack s0: partial land pending; next", dry=True)
        self.assertEqual(self.states(), [])

    def test_a_deferral_without_a_shared_file_posts_nothing(self):
        self.build("is a member of in-flight stack s0; next stack after it concludes")
        self.assertEqual(self.states(), [])

    def test_a_long_path_is_cut_from_the_front_within_the_limit(self):
        SL.DEFERRALS.clear()
        SL.DEFERRALS[3] = (H3, "d/" * 100 + "last.py", 7, None)
        SL.mark_deferred("s9")
        description = self.gh.posts[0][1]["description"]
        self.assertEqual(len(description), SL.STATUS_DESC_MAX)
        self.assertTrue(description.endswith("last.py with #7 in stack s9"), description)


if __name__ == "__main__":
    unittest.main()
