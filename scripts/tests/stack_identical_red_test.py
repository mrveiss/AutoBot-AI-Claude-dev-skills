"""stack-land --build never re-dispatches a red stack (#242): a build whose {pr: head} set equals that of a red stack
(retired or not) is refused naming the earlier stack, and a masked-coverage refusal whose ROOT-gate failures are all
attributed to one member still records that member as a culprit at its head (the #228 exclusion then applies)."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, json, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_identical_red", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_identical_red", loader))
loader.exec_module(SL)
H = {62: "a" * 40, 262: "b" * 40, 265: "c" * 40}
MASKED = ("run coverage: masked/upstream-failed downstream of run-precommit, short-check: skipped python-shard "
          "(their results are unknown)")


def stack(sid, heads=None, **kw):
    heads = H if heads is None else heads
    return {"id": sid, "prs": [{"pr": n, "head": h} for n, h in heads.items()], "landed": [], **kw}


def case(who=()):
    return {"name": "c", "who": {n: ["f"] for n in who}, "slug": {}}


def job(cases, root=True, concl="failure"):
    who = {n: fl for c in cases for n, fl in c["who"].items()}
    return {"name": "j", "conclusion": concl, "who": who, "gap": "", "cases": cases, "root_gate": root}


class IdenticalRed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        p = mock.patch.object(SL, "STATE", self.d)
        p.start()
        self.addCleanup(p.stop)

    def put(self, st):
        (self.d / f"{st['id']}.json").write_text(json.dumps(st), encoding="utf-8")

    def refused(self, st):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            SL.refuse_identical_red(st)
        return err.getvalue()

    def test_a_build_equal_to_a_retired_red_stack_is_refused_and_names_it(self):
        self.put(stack("20261216-1321", retired={"reason": "run concluded failure", "done": True}))
        msg = self.refused(stack("20261216-1337"))
        self.assertIn("build refused: stack 20261216-1321 ran the same members at the same heads", msg)
        self.assertIn("run concluded failure", msg)

    def test_a_red_stack_that_is_not_retired_yet_counts_too(self):
        for key, val in (("partial_verdict", {"verdict": "refused"}), ("bisect", {"red": 3}), ("rerun", True)):
            (self.d / "s1.json").unlink(missing_ok=True)
            self.put(stack("s1", **{key: val}))
            self.assertIn("stack s1", self.refused(stack("s2")), key)

    def test_a_different_head_a_different_set_or_a_stack_that_was_not_red_is_a_new_build(self):
        self.put(stack("s1", retired={"reason": "run concluded failure"}))
        SL.refuse_identical_red(stack("s2", {**H, 62: "d" * 40}))                     # a head moved
        SL.refuse_identical_red(stack("s2", {62: H[62], 262: H[262]}))                # a member dropped
        SL.refuse_identical_red(stack("s2", {**H, 7: "e" * 40}))                      # a member added
        (self.d / "s1.json").unlink()
        for st in (stack("g1", retired={"reason": "every member already merged"}),
                   stack("g2", retired={"reason": "run concluded cancelled"}),         # infrastructure, not red
                   stack("g3", retired={"reason": "run concluded success"}), stack("g4")):
            self.put(st)
        SL.refuse_identical_red(stack("s2"))

    def test_an_unreadable_or_odd_state_file_is_skipped(self):
        (self.d / "bad.json").write_text("not json", encoding="utf-8")
        (self.d / "odd.json").write_text(json.dumps({"id": "odd", "prs": [1]}), encoding="utf-8")
        (self.d / "nil.json").write_text("null", encoding="utf-8")
        self.assertIsNone(SL.identical_red_stack(dict(H)))

    def test_finish_build_refuses_before_pushing_or_dispatching(self):
        self.put(stack("s1", retired={"reason": "run concluded failure"}))
        with mock.patch.object(SL, "git") as git, mock.patch.object(SL, "dispatch_stack") as dispatch, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            SL.finish_build(stack("s2", base="b", tip="t", branch="stack/s2"), False)
        git.assert_not_called()
        dispatch.assert_not_called()


class MaskedRoot(unittest.TestCase):
    def test_a_masked_refusal_with_every_root_failure_owned_names_the_sole_culprit(self):
        self.assertEqual(SL.sole_culprits(MASKED, [job([case([62])]), job([case([62])])]), [62])
        self.assertEqual(SL.sole_culprits(MASKED, [job([case([62]), case([262])])]), [62, 262])

    def test_it_records_nothing_when_a_failing_job_is_not_a_root_gate_or_a_case_is_unowned(self):
        self.assertEqual(SL.sole_culprits(MASKED, [job([case([62])], root=False)]), [])
        self.assertEqual(SL.sole_culprits(MASKED, [job([case([62])]), job([case()])]), [])
        self.assertEqual(SL.sole_culprits(MASKED, []), [])
        self.assertEqual(SL.sole_culprits(MASKED, [job([case([62])], concl="cancelled")]), [])
        self.assertEqual(SL.sole_culprits(MASKED, [job([case([62, 262])])]), [])              # co-owned case

    def test_any_other_refusal_still_records_nothing(self):
        for why in ("run coverage: must-run job `python-shard` is absent from the run", "unattributed failure: j"):
            self.assertEqual(SL.sole_culprits(why, [job([case([62])])]), [], why)

    def test_attribute_red_stack_tags_the_root_gate_jobs_by_ci_job_id(self):
        graph = {"short-check": {"name": "short-check", "needs": []}, "python-shard": {"name": "p", "needs": []}}
        jobs = [{"name": "short-check", "conclusion": "failure", "who": {62: ["f"]}, "gap": "", "cases": []},
                {"name": "p", "conclusion": "failure", "who": {62: ["f"]}, "gap": "", "cases": []}]
        with mock.patch.multiple(SL, ensure_scratch=mock.DEFAULT, member_files=mock.Mock(return_value={62: {"f"}}),
                                 run_jobs=mock.Mock(return_value=[("1", "short-check", "failure")]),
                                 stack_graph=mock.Mock(return_value=graph), tip_files=mock.Mock(return_value=set()),
                                 attributed_jobs=mock.Mock(return_value=jobs), member_churn=mock.Mock(return_value=[])):
            out = SL.attribute_red_stack(stack("s1", {62: H[62]}))
        self.assertEqual([j["root_gate"] for j in out[4]], [True, False])

    def test_cmd_land_partial_records_the_culprit_of_a_masked_refusal_and_still_refuses(self):
        recorded = []
        plan = (MASKED, [], [], {62: ["f"]}, [job([case([62])])])
        with mock.patch.multiple(SL, load=mock.Mock(return_value=stack("s1")),
                                 untested_since=mock.Mock(return_value=""),
                                 split_gate=mock.Mock(return_value=None), refuse_partial_landed=mock.DEFAULT,
                                 attribute_red_stack=mock.Mock(return_value=plan), save=mock.DEFAULT,
                                 record_culprits=mock.Mock(side_effect=lambda st, sole, *a: recorded.append(sole))), \
                contextlib.redirect_stderr(io.StringIO()), mock.patch("builtins.print"), self.assertRaises(SystemExit):
            SL.cmd_land_partial("s1")
        self.assertEqual(recorded, [[62]])


if __name__ == "__main__":
    unittest.main()
