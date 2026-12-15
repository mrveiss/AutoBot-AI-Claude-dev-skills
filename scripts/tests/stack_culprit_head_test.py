"""stack-land --build must not re-admit an attributed culprit of a red stack at the same head (#228): the culprit is
recorded when a concluded red stack's failures are ALL attributed (also when the partial land is refused because main is
untested), check_pr refuses it while its head is unchanged (a verdict, naming the stack), a head move clears it, and a
transient or unattributed failure records nothing."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_culprit", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_culprit", loader))
loader.exec_module(SL)
H1, H2 = "a1" * 20, "b2" * 20
ST = {"id": "s1", "prs": [{"pr": 7, "head": H1}, {"pr": 8, "head": H2}], "landed": []}


class CulpritHeads(unittest.TestCase):
    def setUp(self):
        self.path = SL.STATE / f".{SL.CULPRITS}"
        self.path.unlink(missing_ok=True)
        self.addCleanup(lambda: self.path.unlink(missing_ok=True))

    def test_a_recorded_culprit_is_refused_at_its_head_naming_the_stack(self):
        SL.record_culprits(ST, [7])
        why = SL.culprit_problems(7, {"headRefOid": H1})
        self.assertEqual(why, [f"attributed culprit of s1 at {H1[:9]}; push a fix"])
        self.assertTrue(SL.reason_is_verdict(why[0]))
        self.assertEqual(SL.culprit_problems(8, {"headRefOid": H2}), [])          # #8 was not a culprit

    def test_check_pr_carries_the_refusal_through_admission(self):
        SL.record_culprits(ST, [7])
        f = {"state": "OPEN", "isDraft": False, "baseRefName": "main", "mergeable": "MERGEABLE", "headRefOid": H1,
             "labels": []}
        pcm = mock.Mock()
        pcm._redis.return_value.exists.return_value = False
        pcm.review_ok.return_value = True
        pcm.sh_rc.return_value = (0, "", "")
        with mock.patch.object(SL, "pc", return_value=pcm), mock.patch.object(SL, "thread_problems", return_value=[]):
            self.assertIn(f"attributed culprit of s1 at {H1[:9]}; push a fix", SL.admission_problems(7, f))
            self.assertEqual(SL.admission_problems(7, {**f, "headRefOid": H2}), [])

    def test_a_head_move_makes_the_pr_eligible_again(self):
        SL.record_culprits(ST, [7])
        self.assertEqual(SL.culprit_problems(7, {"headRefOid": H2}), [])
        self.assertEqual(SL.culprit_problems(7, {"headRefOid": H1})[0][:20], "attributed culprit o")

    def test_an_unreadable_or_malformed_record_refuses_nothing(self):
        self.assertEqual(SL.culprit_heads(), {})
        self.path.write_text("[1, 2", encoding="utf-8")
        self.assertEqual(SL.culprit_problems(7, {"headRefOid": H1}), [])

    def attribute(self, why, culprits, rc=("completed", "failure", "", "")):
        out = (why, culprits, [], {}, [])
        return mock.patch.multiple(SL, run_info=mock.Mock(return_value=rc),
                                   attribute_red_stack=mock.Mock(return_value=out))

    def test_a_refused_partial_land_still_records_a_definite_attribution(self):
        with self.attribute("", [7]):
            SL.note_attributed_culprits(ST)
        self.assertEqual(SL.culprit_heads()["7"], {"head": H1, "stack": "s1"})

    def test_a_transient_or_unattributed_failure_records_nothing(self):
        with self.attribute("job x: a case nobody owns", [7]):                      # unattributed: partial_plan refuses
            SL.note_attributed_culprits(ST)
        with self.attribute("", [7], ("completed", "cancelled", "", "")):           # not a red verdict
            SL.note_attributed_culprits(ST)
        with self.attribute("", [7], ("in_progress", "", "", "")):                  # not concluded
            SL.note_attributed_culprits(ST)
        with mock.patch.object(SL, "run_info", side_effect=SystemExit(1)):          # unreadable: noted, not recorded
            SL.note_attributed_culprits(ST)
        self.assertEqual(SL.culprit_heads(), {})

    def test_cmd_land_partial_records_culprits_when_the_plan_is_definite(self):
        patches = dict(load=dict(ST), untested_since="", split_gate=None,
                       attribute_red_stack=("", [7], [8], {}, []), land_partial=0)
        with mock.patch.multiple(SL, **{k: mock.Mock(return_value=v) for k, v in patches.items()}):
            SL.cmd_land_partial("s1")
        self.assertEqual(SL.culprit_heads()["7"]["stack"], "s1")

    def test_the_untested_refusal_records_before_it_dies(self):
        with mock.patch.object(SL, "load", return_value=dict(ST)), \
                mock.patch.object(SL, "untested_since", return_value="s0"), self.attribute("", [7]):
            with self.assertRaises(SystemExit):
                SL.cmd_land_partial("s1")
        self.assertIn("7", SL.culprit_heads())


if __name__ == "__main__":
    unittest.main()
