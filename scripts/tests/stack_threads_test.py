"""stack-land admission refuses unresolved review threads; --build names refused PRs and drops member conflicts."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_threads", "stack-land")


def threads(*resolved):
    return {"repository": {"pullRequest": {"reviewThreads": {"nodes": [{"isResolved": r} for r in resolved]}}}}


class ThreadAdmission(unittest.TestCase):
    def check(self, *resolved):
        pc = mock.Mock(THREADS="reviewThreads(first:60){nodes{isResolved}}")
        pc.gql.return_value = threads(*resolved)
        with mock.patch.object(SL, "pc", return_value=pc):
            return SL.thread_problems(7)

    def test_unresolved_refuses_with_count(self):
        self.assertEqual(self.check(False, True, False),
                         ["2 unresolved review thread(s) (answer every CodeRabbit before CI)"])

    def test_all_resolved_ok(self):
        self.assertEqual(self.check(True, True), [])

    def test_no_threads_ok(self):
        self.assertEqual(self.check(), [])

    def test_admission_includes_thread_problems(self):
        pc = mock.Mock(); pc._redis.return_value.exists.return_value = 0
        pc.review_ok.return_value = True; pc.sh_rc.return_value = (0, "", "")
        f = {"state": "OPEN", "isDraft": False, "baseRefName": "main", "mergeable": "MERGEABLE", "headRefOid": "h" * 40}
        with mock.patch.object(SL, "pc", return_value=pc), \
                mock.patch.object(SL, "thread_problems", return_value=["3 unresolved review thread(s) (x)"]), \
                mock.patch.object(SL, "red_label_problems", return_value=[]):
            self.assertIn("3 unresolved review thread(s) (x)", SL.admission_problems(7, f))


class BuildRefusal(unittest.TestCase):
    def test_refused_line_is_parseable(self):
        def plan(nums, mx, refused=None, inflight=(), seen=None, report=True, lanes=False):
            refused.append((5, "2 unresolved review thread(s) (y)")); return [], "#5 failed a check"
        with mock.patch.object(SL, "plan_prs", side_effect=plan), \
                mock.patch.object(SL, "die", side_effect=SystemExit(1)), mock.patch("builtins.print") as pr:
            with self.assertRaises(SystemExit):
                SL.cmd_build([5, 6], 8, False)
        pr.assert_any_call("REFUSED #5: 2 unresolved review thread(s) (y)")


class DropConflicts(unittest.TestCase):
    def test_member_conflict_dropped_rest_built(self):
        calls = []
        def chain(base, prs, files=None):
            calls.append([n for n, _ in prs])
            ns = [n for n, _ in prs]
            if 2 in ns and ns != [2]:
                return [{"pr": n} for n in ns[:ns.index(2)]], (2, "CONFLICT")
            return [{"pr": n} for n in ns], None
        with mock.patch.object(SL, "merge_chain", side_effect=chain), mock.patch("builtins.print"):
            steps, prs = SL.merge_dropping_conflicts("b", [(1, "a"), (2, "b"), (3, "c")])
        self.assertEqual([n for n, _ in prs], [1, 3])
        self.assertEqual([s["pr"] for s in steps], [1, 3])

    def test_conflict_with_main_refuses_whole_stack(self):
        def chain(base, prs, files=None):
            return [], (2, "CONFLICT")
        with mock.patch.object(SL, "merge_chain", side_effect=chain), \
                mock.patch.object(SL, "die", side_effect=SystemExit(1)), mock.patch("builtins.print") as pr:
            with self.assertRaises(SystemExit):
                SL.merge_dropping_conflicts("b", [(1, "a"), (2, "b")])
        self.assertTrue(any("REFUSED #2" in str(c) for c in pr.call_args_list))


if __name__ == "__main__":
    unittest.main()
