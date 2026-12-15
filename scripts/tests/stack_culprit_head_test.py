"""stack-land --build must not re-admit an attributed culprit of a red stack at the same head (#228).
A SOLE culprit of a concluded red stack (plain `failure`, every case attributed) is recorded per PR; check_pr refuses
it while its head is unchanged and origin/main has not moved (a verdict naming the stack); a head move, a main
merge, a closed PR or a transient, unattributed or co-culprit attribution leaves it eligible."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, io, os, threading, time, unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

REAL_OWN = None
PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_culprit", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_culprit", loader))
loader.exec_module(SL)
REAL_OWN = SL.own_commits_since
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
        self.clean()
        self.own = [True]                                         # head moves carry a commit of the PR's own
        self.main, self.diff = [M1], [set()]                      # origin/main's sha; files main changed since a record
        self.facts = {7: dict(OPEN), 8: {"state": "OPEN", "headRefOid": H2}}
        for name, kw in (("fresh_main_sha", {"side_effect": lambda: self.main[0]}),
                         ("main_changed_files", {"side_effect": lambda n, old: self.diff[0]}),
                         ("own_commits_since", {"side_effect": lambda n, old, new: self.own[0]}),
                         ("pr_facts", {"side_effect": lambda n: self.facts[n]})):
            p = mock.patch.object(SL, name, **kw)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.clean)

    @staticmethod
    def clean():
        for p in SL.STATE.glob(".culprit-*"):
            p.unlink()


class Refusal(Base):
    def test_a_recorded_culprit_is_refused_at_its_head_naming_the_stack(self):
        SL.record_culprits(ST, [7])
        why = SL.culprit_problems(7, {"headRefOid": H1})
        self.assertEqual(why, [f"attributed culprit of s1 at {H1[:9]}; "
                               "push a fix (a main change to its files also re-admits)"])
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

    def test_a_main_change_to_a_named_file_re_admits(self):
        SL.record_culprits(ST, [7], {7: {"own.ts"}}, [job([case(who=[7])])])
        self.diff[0] = {"own.ts", "other.md"}                     # main changed the culprit's own file
        self.assertEqual(SL.culprit_problems(7, {"headRefOid": H1}), [])
        SL.record_culprits(ST, [7], {7: {"own.ts"}}, [{**job([case(who=[7])]), "who": {7: ["named.ts"]}}])
        self.diff[0] = {"named.ts"}                               # ... or a file the failure named
        self.assertEqual(SL.culprit_problems(7, {"headRefOid": H1}), [])

    def test_the_partial_lands_own_merge_does_not_re_admit(self):
        SL.record_culprits(ST, [7], {7: {"own.ts"}}, [job([case(who=[7])])])
        self.main[0] = M2                                         # main advanced by the landable members' merge
        self.diff[0] = {"landed_member.ts"}                       # files that share nothing with the culprit's scope
        self.assertEqual(len(SL.culprit_problems(7, {"headRefOid": H1})), 1)

    def test_an_unreadable_main_diff_stays_refused_and_a_record_with_no_main_never_expires(self):
        SL.record_culprits(ST, [7], {7: {"own.ts"}}, [job([case(who=[7])])])
        self.diff[0] = None                                       # git cannot say: fail closed
        self.assertEqual(len(SL.culprit_problems(7, {"headRefOid": H1})), 1)
        self.main[0] = ""
        SL.record_culprits(ST, [7], {7: {"own.ts"}}, [job([case(who=[7])])])
        self.diff[0] = {"own.ts"}
        self.assertEqual(len(SL.culprit_problems(7, {"headRefOid": H1})), 1)

    def test_the_record_stores_a_fresh_main_and_its_scope(self):
        SL.record_culprits(ST, [7], {7: {"b.ts"}}, [{**job([case(who=[7])]), "who": {7: ["a.ts"]}}])
        self.assertEqual(SL.read_culprit(7), {"head": H1, "stack": "s1", "main": M1, "files": ["a.ts", "b.ts"]})

    def test_a_record_older_than_the_ttl_is_ignored_and_pruned(self):
        SL.record_culprits(ST, [7])
        self.assertEqual(len(SL.culprit_problems(7, {"headRefOid": H1})), 1)
        old = time.time() - (SL.STACK_CULPRIT_TTL_H + 1) * 3600
        os.utime(SL.STATE / ".culprit-7", (old, old))
        self.assertEqual(SL.culprit_problems(7, {"headRefOid": H1}), [])
        SL.prune_culprits()
        self.assertEqual(SL.culprit_files(), [])
        self.assertEqual(SL.STACK_CULPRIT_TTL_H, 24.0)

    def test_a_stray_temp_file_is_not_a_record_and_does_not_crash_pruning(self):
        (SL.STATE / ".culprit-7.1.tmp").write_text("{}", encoding="utf-8")
        SL.record_culprits(ST, [7])
        self.assertEqual([n for n, _ in SL.culprit_files()], [7])
        self.assertEqual(len(SL.culprit_problems(7, {"headRefOid": H1})), 1)

    def test_a_corrupt_or_non_object_record_warns_and_refuses_nothing(self):
        for text in ("[1, 2", "[1]", '{"head": 5}'):
            (SL.STATE / ".culprit-7").write_text(text, encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(SL.culprit_problems(7, {"headRefOid": H1}), [])
            self.assertIn("warning: culprit record .culprit-7", err.getvalue())


class MainDiff(unittest.TestCase):
    def run_diff(self, rc, out, err=""):
        with mock.patch.object(SL, "git", return_value=(rc, out, err)) as g, redirect_stderr(io.StringIO()) as e:
            return SL.main_changed_files(7, "ab" * 20), g.call_args.args, e.getvalue()

    def test_names_with_spaces_and_non_ascii_characters_survive_a_nul_separated_diff(self):
        got, args, _ = self.run_diff(0, "dir/a b.ts\0src/\u00e9t\u00e9.vue\0")
        self.assertEqual(got, {"dir/a b.ts", "src/\u00e9t\u00e9.vue"})
        self.assertEqual(args[:3], ("diff", "-z", "--name-only"))

    def test_an_unreadable_diff_warns_naming_the_pr_and_the_recorded_sha(self):
        got, _, warn = self.run_diff(128, "", "bad object")
        self.assertIsNone(got)
        self.assertIn("#7", warn)
        self.assertIn("abababab", warn)


C1, C2, C3, MS1, MS2, OTHER = ("c1" * 20, "c2" * 20, "c3" * 20, "e1" * 20, "e2" * 20, "f0" * 20)


class HeadMoves(Base):
    """A head move clears the record only with a commit of the PR's own; merges of origin/main alone do not (#232)."""
    def setUp(self):
        super().setUp()
        self.rows, self.rc = [], {}                               # rev-list rows; forced rc by git subcommand
        p = mock.patch.multiple(SL, git=mock.Mock(side_effect=self.git), fetch_overlap=mock.DEFAULT,
                                own_commits_since=REAL_OWN)
        p.start()
        self.addCleanup(p.stop)

    def git(self, *a, **k):
        if a[0] in self.rc:
            return self.rc[a[0]], "", "forced"
        if a[:2] == ("merge-base", "--is-ancestor"):
            return (0 if a[2] in (MS1, MS2) else 1) if a[3] == "origin/main" else 0, "", ""   # old is an ancestor
        if a[0] == "rev-list":
            return 0, "\n".join(" ".join(r) for r in self.rows) + "\n", ""
        return 0, "", ""

    def refused(self, head):
        return len(SL.culprit_problems(7, {"headRefOid": head}))

    def test_a_head_made_only_of_merges_of_origin_main_keeps_the_record_and_the_refusal(self):
        SL.record_culprits(ST, [7])
        self.rows = [[C2, C1, MS2], [C1, H1, MS1]]                # two bot merges of main, the second on the first
        self.assertEqual(self.refused(C2), 1)
        SL.prune_culprits()
        self.facts[7]["headRefOid"] = C2
        SL.prune_culprits()
        self.assertEqual([n for n, _ in SL.culprit_files()], [7])

    def test_a_head_with_a_commit_of_the_prs_own_clears_the_record(self):
        SL.record_culprits(ST, [7])
        for rows in ([[C3, C2], [C2, C1, MS2], [C1, H1, MS1]],         # a non-merge commit after the merges
                     [[C2, C1, OTHER], [C1, H1, MS1]]):                # a merge of something that is not main
            self.rows = rows
            self.assertEqual(self.refused(C3), 0, rows)
        self.facts[7]["headRefOid"] = C3
        SL.prune_culprits()
        self.assertEqual(SL.culprit_files(), [])

    def test_a_rewritten_history_clears_and_an_unreadable_one_keeps_the_record_with_a_warning(self):
        SL.record_culprits(ST, [7])
        self.rc["merge-base"] = 1                                 # `old` is no longer an ancestor: force-pushed
        self.assertEqual(self.refused(C3), 0)
        self.rc["merge-base"] = 128                               # git cannot read it
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(self.refused(C3), 1)
        self.assertIn("unreadable", err.getvalue())

    def test_main_moved_in_a_named_file_still_re_admits_a_merges_only_head(self):
        SL.record_culprits(ST, [7], {7: {"own.ts"}}, [job([case(who=[7])])])
        self.rows = [[C1, H1, MS1]]
        self.assertEqual(self.refused(C1), 1)
        self.diff[0] = {"own.ts"}                                 # main changed a file the failure named
        self.assertEqual(self.refused(C1), 0)


class Pruning(Base):
    def test_a_write_drops_records_whose_head_moved_or_whose_pr_is_closed(self):
        SL.record_culprits(ST, [7, 8])
        self.assertEqual([n for n, _ in SL.culprit_files()], [7, 8])
        self.facts[7]["headRefOid"] = H2                          # #7's head moved
        self.facts[8]["state"] = "CLOSED"                         # #8 is no longer open
        self.facts[9] = {"state": "OPEN", "headRefOid": H1}
        SL.record_culprits({"id": "s2", "prs": [{"pr": 9, "head": H1}]}, [9])
        self.assertEqual([n for n, _ in SL.culprit_files()], [9])

    def test_an_unreadable_pr_keeps_its_record_with_a_warning_for_any_error(self):
        SL.record_culprits(ST, [7])
        for exc in (RuntimeError("boom"), SystemExit(1)):
            self.facts = type("Boom", (), {"__getitem__": lambda self_, k, e=exc: (_ for _ in ()).throw(e)})()
            err = io.StringIO()
            with redirect_stderr(err):
                SL.prune_culprits()
            self.assertIn("kept, PR state unreadable", err.getvalue())
            self.assertEqual([n for n, _ in SL.culprit_files()], [7])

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
        self.assertEqual(SL.read_culprit(7)["main"], M1)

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
