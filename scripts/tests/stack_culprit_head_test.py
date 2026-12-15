"""stack-land --build must not re-admit an attributed culprit of a red stack at the same head (#228).
A SOLE culprit of a concluded red stack (plain `failure`, every case attributed) is recorded per PR; check_pr refuses
it while its head is unchanged and origin/main has not moved (a verdict naming the stack); a head move, a main
merge, a closed PR or a transient, unattributed or co-culprit attribution leaves it eligible."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, io, threading, unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_culprit", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_culprit", loader))
loader.exec_module(SL)
H1, H2, M1, M2 = "a1" * 20, "b2" * 20, "c3" * 20, "d4" * 20
ST = {"id": "s1", "prs": [{"pr": 7, "head": H1}, {"pr": 8, "head": H2}], "landed": []}
FE = "autobot-frontend"
OPEN = {"state": "OPEN", "headRefOid": H1}


def case(who=(), slug=()):
    return {"name": "c", "who": {n: ["f"] for n in who}, "slug": {n: ["g"] for n in slug}}


def job(cases, concl="failure"):
    who = {n: fl for c in cases for n, fl in {**c["slug"], **c["who"]}.items()}
    return {"name": "j", "conclusion": concl, "who": who, "gap": "", "cases": cases}


class Base(unittest.TestCase):
    def setUp(self):
        for p in SL.culprit_files():
            p.unlink()
        self.main = [M1]
        self.facts = {7: dict(OPEN), 8: {"state": "OPEN", "headRefOid": H2}}
        for name, kw in (("origin_main_sha", {"side_effect": lambda: self.main[0]}),
                         ("pr_facts", {"side_effect": lambda n: self.facts[n]})):
            p = mock.patch.object(SL, name, **kw)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: [p.unlink() for p in SL.culprit_files()])


class Refusal(Base):
    def test_a_recorded_culprit_is_refused_at_its_head_naming_the_stack(self):
        SL.record_culprits(ST, [7])
        why = SL.culprit_problems(7, {"headRefOid": H1})
        self.assertEqual(why, [f"attributed culprit of s1 at {H1[:9]}; push a fix (a main merge also re-admits)"])
        self.assertTrue(SL.reason_is_verdict(why[0]))
        self.assertEqual(SL.culprit_problems(8, {"headRefOid": H2}), [])

    def test_check_pr_carries_the_refusal_through_admission(self):
        SL.record_culprits(ST, [7])
        f = {"state": "OPEN", "isDraft": False, "baseRefName": "main", "mergeable": "MERGEABLE", "headRefOid": H1,
             "labels": []}
        pcm = mock.Mock()
        pcm._redis.return_value.exists.return_value = False
        pcm.review_ok.return_value = True
        pcm.sh_rc.return_value = (0, "", "")
        with mock.patch.object(SL, "pc", return_value=pcm), mock.patch.object(SL, "thread_problems", return_value=[]):
            self.assertTrue([w for w in SL.admission_problems(7, f) if w.startswith("attributed culprit of s1")])
            self.assertEqual(SL.admission_problems(7, {**f, "headRefOid": H2}), [])

    def test_a_head_move_makes_the_pr_eligible_again(self):
        SL.record_culprits(ST, [7])
        self.assertEqual(SL.culprit_problems(7, {"headRefOid": H2}), [])

    def test_a_main_merge_re_admits_and_an_unreadable_main_stays_refused(self):
        SL.record_culprits(ST, [7])
        self.main[0] = M2
        self.assertEqual(SL.culprit_problems(7, {"headRefOid": H1}), [])
        self.main[0] = ""                                         # cannot say: fail closed
        self.assertEqual(len(SL.culprit_problems(7, {"headRefOid": H1})), 1)

    def test_a_record_written_with_no_main_sha_never_expires_on_main(self):
        self.main[0] = ""
        SL.record_culprits(ST, [7])
        self.main[0] = M2
        self.assertEqual(len(SL.culprit_problems(7, {"headRefOid": H1})), 1)

    def test_a_corrupt_or_non_object_record_warns_and_refuses_nothing(self):
        for text in ("[1, 2", "[1]", '{"head": 5}'):
            (SL.STATE / ".culprit-7").write_text(text, encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(SL.culprit_problems(7, {"headRefOid": H1}), [])
            self.assertIn("warning: culprit record .culprit-7", err.getvalue())


class Pruning(Base):
    def test_a_write_drops_records_whose_head_moved_or_whose_pr_is_closed(self):
        SL.record_culprits(ST, [7, 8])
        self.assertEqual([p.name for p in SL.culprit_files()], [".culprit-7", ".culprit-8"])
        self.facts[7]["headRefOid"] = H2                          # #7's head moved
        self.facts[8]["state"] = "CLOSED"                         # #8 is no longer open
        self.facts[9] = {"state": "OPEN", "headRefOid": H1}
        SL.record_culprits({"id": "s2", "prs": [{"pr": 9, "head": H1}]}, [9])
        self.assertNotIn(".culprit-7", [p.name for p in SL.culprit_files()])
        self.assertNotIn(".culprit-8", [p.name for p in SL.culprit_files()])
        self.assertIn(".culprit-9", [p.name for p in SL.culprit_files()])

    def test_two_writers_both_survive(self):
        self.facts[8] = {"state": "OPEN", "headRefOid": H2}
        ts = [threading.Thread(target=SL.record_culprits, args=({"id": f"s{n}", "prs": [{"pr": n, "head": h}]}, [n]))
              for n, h in ((7, H1), (8, H2))]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual({SL.read_culprit(n)["stack"] for n in (7, 8)}, {"s7", "s8"})


class SoleAttribution(Base):
    ORDER, FILES = [7, 8, 9], {7: {f"{FE}/src/a.ts"}, 8: {f"{FE}/src/b.ts"}, 9: {"autobot-backend/x.py"}}

    def plan(self, jobs, churn=()):
        why, culprits, _ = SL.partial_plan(self.ORDER, self.FILES, jobs, churn=churn)
        return why, culprits, SL.sole_culprits(why, jobs)

    def test_one_owner_of_a_case_is_a_sole_culprit(self):
        self.assertEqual(self.plan([job([case(who=[7])])]), ("", [7], [7]))

    def test_a_slug_only_case_with_churn_co_culprits_records_nothing(self):
        why, culprits, sole = self.plan([job([case(slug=[7])])], churn=[8])
        self.assertEqual((why, culprits, sole), ("", [7, 8], []))

    def test_an_all_frontend_blame_of_several_members_records_nothing(self):
        why, culprits, sole = self.plan([job([case(who=[7, 8])])])
        self.assertEqual((why, culprits, sole), ("", [7, 8], []))

    def test_an_unattributed_plan_records_nothing(self):
        why, _, sole = self.plan([job([case()])])
        self.assertTrue(why)
        self.assertEqual(sole, [])

    def test_only_a_plain_failure_conclusion_records(self):
        for concl in ("cancelled", "timed_out", "startup_failure"):
            self.assertEqual(SL.sole_culprits("", [job([case(who=[7])], concl)]), [], concl)
        self.assertEqual(SL.sole_culprits("", [job([case(who=[7])])]), [7])


class Recording(Base):
    def attribute(self, jobs, why="", rc=("completed", "failure", "", "")):
        return mock.patch.multiple(SL, run_info=mock.Mock(return_value=rc),
                                   attribute_red_stack=mock.Mock(return_value=(why, [7], [], {}, jobs)))

    def test_a_refused_partial_land_still_records_a_sole_attribution(self):
        with self.attribute([job([case(who=[7])])]):
            SL.note_attributed_culprits(ST)
        self.assertEqual(SL.read_culprit(7), {"head": H1, "stack": "s1", "main": M1})

    def test_a_run_that_is_not_a_plain_failure_records_nothing(self):
        for rc in (("completed", c, "", "") for c in ("cancelled", "timed_out", "startup_failure")):
            with self.attribute([job([case(who=[7])])], rc=rc):
                SL.note_attributed_culprits(ST)
        with self.attribute([job([case(who=[7])])], rc=("in_progress", "", "", "")):
            SL.note_attributed_culprits(ST)
        with self.attribute([job([case(who=[7])])], why="a case nobody owns"):
            SL.note_attributed_culprits(ST)
        with mock.patch.object(SL, "run_info", side_effect=SystemExit(1)):
            SL.note_attributed_culprits(ST)
        self.assertEqual(SL.culprit_files(), [])

    def test_cmd_land_partial_records_sole_culprits_when_the_plan_is_definite(self):
        patches = dict(load=dict(ST), untested_since="", split_gate=None, land_partial=0,
                       attribute_red_stack=("", [7], [8], {}, [job([case(who=[7])])]))
        with mock.patch.multiple(SL, **{k: mock.Mock(return_value=v) for k, v in patches.items()}):
            SL.cmd_land_partial("s1")
        self.assertEqual(SL.read_culprit(7)["stack"], "s1")

    def test_the_untested_refusal_records_before_it_dies(self):
        with mock.patch.object(SL, "load", return_value=dict(ST)), \
                mock.patch.object(SL, "untested_since", return_value="s0"), \
                self.attribute([job([case(who=[7])])]):
            with self.assertRaises(SystemExit):
                SL.cmd_land_partial("s1")
        self.assertIsNotNone(SL.read_culprit(7))


if __name__ == "__main__":
    unittest.main()
