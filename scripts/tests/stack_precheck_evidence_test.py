"""#188: an ejecting pre-check keeps its failure evidence. Behavioural: the awk extractor runs on a pytest-shaped log,
the remote scripts run in real bash with a stub `python`, ssh/state/retire are fakes."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, json, os, subprocess, tempfile, time, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_evidence", "stack-land")
ENV = {"SIDE_TEST_HOST": "h", "SIDE_TEST_USER": "u", "SIDE_TEST_KEY": "k"}
LOG = """\
............F.....E                                                      [100%]
==================================== ERRORS ====================================
________________________ ERROR collecting b/y_test.py _________________________
ImportError while importing test module 'b/y_test.py'.
E   ModuleNotFoundError: No module named 'nope'
=================================== FAILURES ===================================
______________________________ test_adds_numbers _______________________________

    def test_adds_numbers():
>       assert add(1, 2) == 4
E       assert 3 == 4
E        +  where 3 = add(1, 2)

a/x_test.py:7: AssertionError
______________________ TestK.test_two[param-1] ______________________
self = <a.x_test.TestK object at 0x7f>

    def test_two(self):
>       raise ValueError("bad")
E       ValueError: bad

a/x_test.py:15: ValueError
=========================== short test summary info ============================
FAILED a/x_test.py::test_adds_numbers - assert 3 == 4
ERROR b/y_test.py - ModuleNotFoundError: No module named 'nope'
========================= 2 failed, 1 error in 1.20s ==========================
"""


def awk(log, cap=SL.FAILURE_LINES, per=SL.FAILURE_TEST_LINES, w=SL.FAILURE_LINE_WIDTH):
    argv = ["awk", "-v", f"cap={cap}", "-v", f"per={per}", "-v", f"w={w}", SL.FBLK_AWK]
    run = subprocess.run(argv, input=log, capture_output=True, text=True, encoding="utf-8", check=True)
    return run.stdout.splitlines()


def failure(name, n_e, tail="x.py:1: AssertionError", width=10):
    return f"{'_' * 5} {name} {'_' * 5}\n>   assert 0\n" + "".join(f"E   {'z' * width} {i}\n" for i in range(n_e)) + \
        tail + "\n"


class BlockExtraction(unittest.TestCase):
    def test_keeps_header_assertion_e_lines_and_location_of_each_failure(self):
        got = awk(LOG)
        want = ["@@FBLK ________________________ ERROR collecting b/y_test.py _________________________",
                "@@FBLK E   ModuleNotFoundError: No module named 'nope'",
                "@@FBLK ______________________________ test_adds_numbers _______________________________",
                "@@FBLK >       assert add(1, 2) == 4", "@@FBLK E       assert 3 == 4",
                "@@FBLK E        +  where 3 = add(1, 2)", "@@FBLK a/x_test.py:7: AssertionError",
                "@@FBLK ______________________ TestK.test_two[param-1] ______________________",
                '@@FBLK >       raise ValueError("bad")', "@@FBLK E       ValueError: bad",
                "@@FBLK a/x_test.py:15: ValueError"]
        self.assertEqual(got, want)

    def test_nothing_outside_the_failure_sections(self):
        self.assertEqual(awk("== test session starts ==\nE   stray\n== 1 passed in 0.1s ==\n"), [])

    def test_cap_cuts_the_block_and_says_so(self):
        got = awk(LOG, cap=4)
        self.assertEqual(len(got), 5)
        self.assertEqual(got[-1], "@@FBLK [failure block cut at 4 lines]")

    def test_cap_comes_from_the_env_backed_constants(self):
        for v in (f"cap={SL.FAILURE_LINES}", f"per={SL.FAILURE_TEST_LINES}", f"w={SL.FAILURE_LINE_WIDTH}"):
            self.assertIn(v, SL.fblk_function())
        self.assertEqual((SL.FAILURE_LINES, SL.FAILURE_TEST_LINES, SL.FAILURE_LINE_WIDTH), (60, 15, 400))

    def test_one_noisy_test_cannot_starve_the_others(self):
        log = "=== FAILURES ===\n" + failure("test_noisy", 50) + failure("test_quiet", 1, "q.py:9: ValueError")
        got = awk(log, cap=60, per=5)
        self.assertEqual(len([l for l in got if "zzz" in l]), 5)   # 4 noisy (budget 5 incl. the `>` line) + 1 quiet
        self.assertIn("@@FBLK q.py:9: ValueError", got)
        self.assertIn("@@FBLK x.py:1: AssertionError", got)          # the location of the noisy test is kept too
        self.assertNotIn("@@FBLK [failure block cut at 60 lines]", got)

    def test_long_lines_are_truncated(self):
        got = awk("=== FAILURES ===\n" + failure("t", 1, width=900), w=50)
        self.assertTrue(all(len(l) <= len("@@FBLK ") + 50 for l in got))

    def test_captured_output_is_not_taken_for_failure_lines(self):
        log = failure("t", 1) + "-------- Captured stdout call --------\nE   noise from a log\nlog.py:3: also noise\n"
        self.assertFalse([l for l in awk("=== FAILURES ===\n" + log) if "noise" in l])


# pytest's getbasetemp for a given --basetemp: remove it if present, then mkdir WITHOUT parents (exit 4 = setup error).
PYTEST_BASETEMP = ('for a; do case "$a" in --basetemp=*) bt="${a#--basetemp=}"; rm -rf "$bt"; '
                   'mkdir -m 700 "$bt" || exit 4;; esac; done;')


class RemoteScripts(unittest.TestCase):
    """The real remote bash with a stub `python` that prints LOG and exits with $FAKE_RC. Like pytest, the stub
    creates its --basetemp without parents (`Path.mkdir`), so a script that never made the parent fails (#191)."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        b = self.tmp / "bin"
        b.mkdir()
        (self.tmp / "log").write_text(LOG, encoding="utf-8")
        for name, body in (("python", f'case "$*" in "-m pytest"*) {PYTEST_BASETEMP} cat {self.tmp}/log; '
                                      f'exit "$FAKE_RC";; '
                                      f'"-c import xdist"*) exit 1;; esac; exit 0'),
                           ("ionice", 'shift; exec "$@"')):
            (b / name).write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf-8")
            (b / name).chmod(0o755)
        self.env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}"}
        wf = self.tmp / SL.AUDIT_WORKFLOW         # the audit step is read from the checkout's own workflow (#258)
        wf.parent.mkdir(parents=True)
        wf.write_text(f"jobs:\n  {SL.AUDIT_JOB}:\n    steps:\n      - name: {SL.AUDIT_STEP_NAME}\n"
                      "        run: |\n          python scripts/audit_api_wiring.py\n", encoding="utf-8")

    def bash(self, script, rc):
        pre = f'R="{self.tmp}/root"; W="$R/work/t1"; BT="$R/bt/t1"; mkdir -p "$R/work" "$R/bt"; cd "{self.tmp}"\n'
        return subprocess.run(["bash", "-c", pre + script], env={**self.env, "FAKE_RC": str(rc)}, capture_output=True,
                              text=True, encoding="utf-8", timeout=120).stdout

    def evidence(self):
        return self.tmp / "root" / "evidence"

    def test_full_failing_run_keeps_the_log_and_emits_block_and_path(self):
        out = self.bash(SL.precheck_run_script(), 1)
        self.assertIn(f"@@EVID {self.evidence()}/t1", out)
        self.assertIn("@@FBLK E       assert 3 == 4", out)
        self.assertEqual(sorted(p.name for p in (self.evidence() / "t1").iterdir()), ["t1.audit.log", "t1.pytest.log"])
        self.assertIn("test_adds_numbers", (self.evidence() / "t1" / "t1.pytest.log").read_text(encoding="utf-8"))
        self.assertFalse((self.tmp / "root" / "work" / "t1.pytest.log").exists())

    def test_full_passing_run_removes_its_logs_and_keeps_no_evidence(self):
        out = self.bash(SL.precheck_run_script(), 0)
        self.assertNotIn("@@EVID", out)
        self.assertNotIn("@@FBLK", out)
        self.assertFalse(self.evidence().exists())
        self.assertEqual(list((self.tmp / "root" / "work").glob("t1.*log")), [])

    def groups(self, rc):
        pre = f'S=$SECONDS; V="{self.tmp}/v"; SEL=(a_test.py b/c_test.py)\n'
        return self.bash(pre + SL.targeted_groups_script(), rc)

    def test_targeted_failing_groups_keep_their_logs_and_emit_block_and_path(self):
        out = self.groups(1)
        self.assertIn(f"@@EVID {self.evidence()}/t1", out)
        self.assertIn("@@FBLK a/x_test.py:7: AssertionError", out)
        self.assertEqual(len(list((self.evidence() / "t1").glob("*.log"))), 2)    # one per group (a_test.py, b/)

    def test_targeted_groups_get_their_basetemp_parent(self):
        out = self.groups(0)
        self.assertIn("@@GROUP . rc=0", out)    # without the parent the stub, like pytest, fails setup: rc=4
        self.assertIn("@@GROUP b rc=0", out)
        self.assertIn("@@PYTEST rc=0", out)
        self.assertTrue((self.tmp / "root" / "bt" / "t1" / "1").is_dir())   # the caller's trap removes it

    def test_targeted_passing_groups_remove_their_logs(self):
        out = self.groups(0)
        self.assertNotIn("@@EVID", out)
        self.assertFalse(self.evidence().exists())
        self.assertEqual(list((self.tmp / "root" / "work").glob("t1.*.log")), [])


EVID = "@@EVID /home/u/side-test/precheck/evidence/targeted-7-abc12345"
OUT = "\n".join(["@@SEL 1", "@@GROUP . rc=1 n=1", "@@FAIL FAILED a/x_test.py::test_adds_numbers - assert 3 == 4",
                 "@@FBLK ___ test_adds_numbers ___", "@@FBLK E       assert 3 == 4",
                 "@@FBLK a/x_test.py:7: AssertionError", EVID, "@@PYTEST rc=1 seconds=2"])


class EjectionState(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        for p in (mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "save"),
                  mock.patch.dict(SL.EJECTIONS, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def targeted(self):
        with mock.patch.object(SL, "pr_changed_files", return_value=["a/x.py"]), \
                mock.patch.object(SL, "targeted_candidates", return_value=["a/x_test.py"]), \
                mock.patch.object(SL, "pr_merge_info", return_value=("m" * 40, "h" * 40, "")), \
                mock.patch.object(SL, "ssh_run", return_value=(1, OUT)), contextlib.redirect_stdout(self.out):
            return SL.targeted_one(7)

    def test_targeted_ejection_prints_block_and_log_path_and_records_them(self):
        self.assertTrue(self.targeted().startswith("fail"))
        text = self.out.getvalue()
        self.assertIn("#7 E       assert 3 == 4", text)
        self.assertIn(f"#7 pytest log kept on the pre-check host: {EVID.split()[1]}", text)
        rec = SL.EJECTIONS[7]
        self.assertEqual(rec["block"], ["___ test_adds_numbers ___", "E       assert 3 == 4",
                                        "a/x_test.py:7: AssertionError"])
        self.assertEqual((rec["evidence"], rec["tags"]), (EVID.split()[1], ["targeted-7-abc12345"]))

    def test_full_precheck_ejection_is_stored_under_the_attributed_pr(self):
        st = {"branch": "stack/x", "prs": [{"pr": 7}]}
        full = OUT.replace("@@SEL 1", "@@REF " + "a" * 40) + "\n@@AUDIT rc=0 seconds=1\n"
        with mock.patch.object(SL, "ssh_run", return_value=(1, full)), \
                mock.patch.object(SL, "member_files", return_value={7: {"a/x_test.py"}}), \
                contextlib.redirect_stdout(self.out):
            self.assertFalse(SL.run_precheck("stack/x", st))
        self.assertEqual(st["ejections"]["7"]["block"][1], "E       assert 3 == 4")
        self.assertEqual(st["ejections"]["7"]["tags"], ["targeted-7-abc12345"])
        self.assertIn("pytest log kept on the pre-check host", self.out.getvalue())
        SL.save.assert_called()

    def test_build_state_carries_the_targeted_ejections(self):
        self.targeted()
        self.assertEqual(SL.ejections_state()["7"]["tags"], ["targeted-7-abc12345"])


TAG = "targeted-7-abc12345"


def stack(**kw):
    rec = {"tags": [TAG], "evidence": f"/x/evidence/{TAG}", "block": [], "verdict": "f"}
    ej = {"7": rec, "8": dict(rec, tags=[TAG])}
    return {"id": "s1", "branch": "stack/s1", "tip": "a" * 40, "ejections": ej, **kw}


class RetireRemovesEvidence(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(SL, "save")
        q.start()
        self.addCleanup(q.stop)

    def test_removes_each_evidence_directory_once_with_a_bounded_call(self):
        st = stack()
        with mock.patch.object(SL, "ssh_run", return_value=(0, "")) as run:
            self.assertEqual(SL.retire_evidence(st), [])
        run.assert_called_once()
        self.assertIn(f'timeout {SL.EVIDENCE_RM_TIMEOUT} rm -rf -- "$HOME/side-test/precheck/evidence/{TAG}"',
                      run.call_args.args[0])
        self.assertGreater(run.call_args.args[1], SL.EVIDENCE_RM_TIMEOUT)
        self.assertEqual([r["tags"] for r in st["ejections"].values()], [[], []])
        with mock.patch.object(SL, "ssh_run") as again:
            SL.retire_evidence(st)
        again.assert_not_called()

    def test_failed_or_timed_out_removal_is_a_named_warning_and_keeps_the_tag(self):
        for effect in ((1, "denied"), subprocess.TimeoutExpired("ssh", 1)):
            st = stack()
            with mock.patch.object(SL, "ssh_run", side_effect=[effect]):
                warn = SL.retire_evidence(st)
            self.assertEqual(len(warn), 1)
            self.assertIn(f"evidence {TAG}", warn[0])
            self.assertEqual([r["tags"] for r in st["ejections"].values()], [[TAG], [TAG]])

    def test_unsafe_and_non_ascii_tags_are_never_sent_to_the_host(self):
        for bad in ("../x; rm -rf ~", "\u00e9vidence", "\u0663x", ".hidden", "a b"):
            st = stack()
            for r in st["ejections"].values():
                r["tags"] = [bad]
            with mock.patch.object(SL, "ssh_run") as run:
                self.assertIn("unsafe tag", SL.retire_evidence(st)[0])
            run.assert_not_called()

    def test_retire_branches_alone_never_removes_evidence_but_retire_stack_does_at_the_end(self):
        for gone in (True, False):
            st = stack()
            with mock.patch.object(SL, "retire_one", return_value=gone), \
                    mock.patch.object(SL, "retire_evidence", return_value=["w"]) as ev:
                self.assertEqual(SL.retire_branches(st, {st["branch"]: st["tip"]}, "t"), [])
                ev.assert_not_called()
                warn = SL.retire_stack(st, {st["branch"]: st["tip"]}, "t")
            self.assertEqual((ev.called, warn, st.get("ended", False)), (gone, ["w"] if gone else [], gone))

    def test_a_failed_removal_is_retried_by_the_next_status_even_though_the_stack_is_done(self):
        st = stack(retired={"done": True, "tips": {}, "gone": [], "reason": "r"}, ended=True, run_id=5)
        with mock.patch.object(SL, "ssh_run", side_effect=[(1, "denied")]):
            self.assertEqual(len(SL.retire_if_concluded(st, "completed", "failure")), 1)
        with mock.patch.object(SL, "ssh_run", return_value=(0, "")) as run:
            self.assertEqual(SL.retire_if_concluded(st, "completed", "failure"), [])
        run.assert_called_once()
        with mock.patch.object(SL, "ssh_run") as run:
            SL.retire_if_concluded(st, "completed", "failure")
        run.assert_not_called()

    def test_a_done_stack_that_never_ended_keeps_its_evidence(self):
        st = stack(retired={"done": True, "tips": {}, "gone": [], "reason": "pre-check failed"})
        with mock.patch.object(SL, "ssh_run") as run:
            self.assertEqual(SL.retire_if_concluded(st, "completed", "failure"), [])
        run.assert_not_called()

    def test_land_cleanup_removes_evidence_after_the_branch_delete(self):
        st, order = stack(tip_tree="t" * 40), []
        with mock.patch.object(SL, "cleanup_main_tree", return_value="t" * 40), \
                mock.patch.object(SL, "unhold_merged"), mock.patch.object(SL, "start_scan"), \
                mock.patch.object(SL, "delete_stack_branch", side_effect=lambda *a: order.append("delete")), \
                mock.patch.object(SL, "ssh_run", side_effect=lambda *a: (order.append("rm"), (0, ""))[1]):
            warn = []
            self.assertIsNone(SL.land_cleanup(st, warn))
        self.assertEqual((order, warn, st["ended"]), (["delete", "rm"], [], True))


class FailedPrecheckKeepsItsEvidence(unittest.TestCase):
    """The real chain run_precheck -> retire_failed_precheck -> retire_branches: only the remote and git are fakes."""
    def test_evidence_survives_the_retire_of_a_failed_precheck(self):
        st = {"id": "s1", "branch": "stack/s1", "tip": "a" * 40, "prs": [{"pr": 7}]}
        full = OUT.replace("@@SEL 1", "@@REF " + "a" * 40) + "\n@@AUDIT rc=0 seconds=1\n"
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "ssh_run", return_value=(1, full)) as run, \
                mock.patch.object(SL, "member_files", return_value={7: {"a/x_test.py"}}), \
                mock.patch.object(SL, "remote_tip", return_value="a" * 40), \
                mock.patch.object(SL, "delete_branches", return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(SL.run_precheck("stack/s1", st))
            SL.retire_failed_precheck(st)
        run.assert_called_once()                       # the pre-check itself; no `rm -rf` call followed
        self.assertTrue(st["retired"]["done"])
        self.assertNotIn("ended", st)
        self.assertEqual(st["ejections"]["7"]["tags"], ["targeted-7-abc12345"])


class ReprecheckKeepsEveryTag(unittest.TestCase):
    def test_second_ejection_appends_the_tag_and_never_overwrites(self):
        st = {}
        first = {"verdict": "f", "block": ["a"], "evidence": "/e/one", "tags": ["one"]}
        second = {"verdict": "f", "block": ["b"], "evidence": "/e/two", "tags": ["two"]}
        with mock.patch.object(SL, "save"), contextlib.redirect_stdout(io.StringIO()):
            SL.record_ejection(st, [7], first)
            SL.record_ejection(st, [7], second)
            SL.record_ejection(st, [7], second)
        self.assertEqual(st["ejections"]["7"]["tags"], ["one", "two"])
        self.assertEqual(st["ejections"]["7"]["block"], ["b"])


SECS = ("_____ test_a _____\n>   assert 0\nE   a failed\na/x_test.py:7: AssertionError\n"
        "_____ test_b _____\n>   assert 0\nE   b failed\nb/y_test.py:9: AssertionError\n"
        "_____ test_c _____\n>   assert 0\nE   c failed\nz/other.py:3: AssertionError\n").splitlines()
WHO = {7: ["a/x_test.py"], 8: ["b/y_test.py"]}


class PerPrSplit(unittest.TestCase):
    def test_each_attributed_pr_gets_only_its_own_sections_and_the_rest_goes_to_stack(self):
        got = SL.split_block(SECS, WHO)
        self.assertEqual(set(got), {"7", "8", "stack"})
        self.assertEqual(got["7"][-1], "a/x_test.py:7: AssertionError")
        self.assertEqual([l for l in got["8"] if "failed" in l], ["E   b failed"])
        self.assertEqual([l for l in got["stack"] if "failed" in l], ["E   c failed"])

    def test_the_cap_applies_to_each_pr_not_to_the_run(self):
        big = []
        for name, path in (("t1", "a/x_test.py"), ("t2", "b/y_test.py")):
            big += [f"_____ {name} _____"] + [f"E   line {i}" for i in range(10)] + [f"{path}:1: Error"]
        with mock.patch.object(SL, "FAILURE_LINES", 6):
            got = SL.split_block(big, WHO)
        for k in ("7", "8"):
            self.assertEqual(len(got[k]), 7)
            self.assertEqual(got[k][-1], "[failure block cut at 6 lines]")

    def test_the_remote_extract_is_sized_by_the_number_of_members(self):
        self.assertIn(f"cap={SL.FAILURE_LINES * 3}", SL.fblk_function(3))
        self.assertIn(f"cap={SL.FAILURE_LINES}", SL.fblk_function())

    def test_a_full_precheck_stores_the_split_blocks_under_each_attributed_pr(self):
        st = {"branch": "stack/x", "prs": [{"pr": 7}, {"pr": 8}]}
        out = "\n".join(["@@REF " + "a" * 40, "@@FAIL FAILED a/x_test.py::test_a - x",
                         "@@FAIL FAILED b/y_test.py::test_b - y", *("@@FBLK " + l for l in SECS),
                         "@@EVID /r/evidence/t1", "@@PYTEST rc=1 seconds=1", "@@AUDIT rc=0 seconds=1"])
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "ssh_run", return_value=(1, out)) as run, \
                mock.patch.object(SL, "member_files", return_value={7: {"a/x_test.py"}, 8: {"b/y_test.py"}}), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(SL.run_precheck("stack/x", st))
        self.assertIn(f"cap={SL.FAILURE_LINES * 2}", run.call_args.args[0])
        ej = st["ejections"]
        self.assertEqual(sorted(ej), ["7", "8", "stack"])
        self.assertEqual([l for l in ej["7"]["block"] if "failed" in l], ["E   a failed"])
        self.assertEqual(ej["7"]["tags"], ["t1"])


class UnnamedPrStillGetsItsOwnRecord(unittest.TestCase):
    def test_an_ejected_pr_whose_files_no_section_names_gets_the_pointer_and_the_shared_block(self):
        st = {"branch": "stack/x", "prs": [{"pr": 7}, {"pr": 9}]}
        lines = ["@@FBLK " + l for l in SECS[:4] + SECS[8:]]      # test_a (PR 7's file) and test_c (named by nobody)
        res = {**SL.parse_precheck("\n".join(["@@PYTEST rc=1 seconds=1", "@@EVID /r/evidence/t1"] + lines)),
               "fails": [], "ptail": [], "atail": []}
        out = io.StringIO()
        with mock.patch.object(SL, "save"), contextlib.redirect_stdout(out):
            SL.eject_precheck(st, res, {7: ["a/x_test.py"], 9: ["c/z_test.py"]})
        ej = st["ejections"]
        self.assertEqual(sorted(ej), ["7", "9", "stack"])
        self.assertEqual(ej["9"]["block"], [SL.NO_SECTION_POINTER] + ej["stack"]["block"])
        self.assertIn("E   c failed", ej["9"]["block"])
        self.assertNotIn("E   a failed", ej["9"]["block"])
        self.assertEqual(ej["9"]["tags"], ["t1"])
        self.assertIn(f"#9 {SL.NO_SECTION_POINTER}", out.getvalue())

    def test_when_every_section_is_claimed_the_unnamed_pr_gets_the_whole_capped_block(self):
        res = SL.parse_precheck("\n".join(["@@FBLK " + l for l in SECS[:4]]))
        with mock.patch.object(SL, "FAILURE_LINES", 3):
            got = SL.own_records(SL.split_block(res["fblk"], {7: ["a/x_test.py"]}), {7: ["a/x_test.py"], 9: []}, res)
        self.assertEqual(got["9"], [SL.NO_SECTION_POINTER] + res["fblk"][:3] + ["[failure block cut at 3 lines]"])


class EmptyExtractFallback(unittest.TestCase):          # #190
    WHO = {7: ["a/x_test.py"], 9: ["c/z_test.py"]}

    def own(self, res):
        return SL.own_records({}, self.WHO, res)

    def test_the_pointer_describes_the_shared_block_that_follows(self):
        self.assertIn("below", SL.NO_SECTION_POINTER)
        self.assertNotIn("filed under the stack record", SL.NO_SECTION_POINTER)

    def test_an_empty_extract_falls_back_to_the_capped_pytest_tail(self):
        got = self.own({"fblk": [], "ptail": ["FAILED a - boom", "1 failed"]})
        self.assertEqual(got["9"], [SL.NO_SECTION_POINTER, "FAILED a - boom", "1 failed"])

    def test_no_extract_and_no_tail_names_the_evidence_log(self):
        got = self.own({"fblk": [], "ptail": []})
        self.assertEqual(got["9"], [SL.NO_SECTION_POINTER, SL.NO_EXTRACT_POINTER])


class FailedPrecheckSplitCleanup(unittest.TestCase):
    def test_split_cleanup_of_a_failed_precheck_stack_keeps_its_evidence_and_says_so(self):
        st = stack(retired={"reason": SL.PRECHECK_RETIRE_REASON, "tips": {}, "gone": [], "done": False, "at": "t"})
        out = io.StringIO()
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "load", return_value=st), \
                mock.patch.object(SL, "retire_one", return_value=True), \
                mock.patch.object(SL, "ssh_run") as run, contextlib.redirect_stdout(out):
            self.assertEqual(SL.cmd_split_cleanup("s1"), 0)
        run.assert_not_called()
        self.assertIn(f"evidence kept: pre-check failed; removed by the age sweep after {SL.EVIDENCE_TTL_DAYS} days",
                      out.getvalue())
        self.assertEqual(st["ejections"]["7"]["tags"], [TAG])
        self.assertNotIn("ended", st)

    def test_split_cleanup_of_an_ordinary_stack_still_removes_it(self):
        st = stack(retired={"reason": "run concluded failure", "tips": {}, "gone": [], "done": False, "at": "t"})
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "load", return_value=st), \
                mock.patch.object(SL, "retire_one", return_value=True), \
                mock.patch.object(SL, "ssh_run", return_value=(0, "")) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(SL.cmd_split_cleanup("s1"), 0)
        run.assert_called_once()


class AgeSweep(unittest.TestCase):
    """The remote backstop, real bash: old evidence directories go, young ones and a missing directory are fine."""
    def run_sweep(self, root, env=None):
        return subprocess.run(["bash", "-c", f'R="{root}"\n' + SL.evidence_sweep_script()], capture_output=True,
                              text=True, encoding="utf-8", env=env, timeout=60)

    def test_a_hung_rm_times_out_with_a_named_warning_and_the_setup_carries_on(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as b:
            old = Path(d) / "evidence" / "old"
            old.mkdir(parents=True)
            t = time.time() - (SL.EVIDENCE_TTL_DAYS + 3) * 86400
            os.utime(old, (t, t))
            (Path(b) / "rm").write_text("#!/usr/bin/env bash\nexec >/dev/null 2>&1\nsleep 5\n", encoding="utf-8")
            (Path(b) / "rm").chmod(0o755)
            with mock.patch.object(SL, "EVIDENCE_RM_TIMEOUT", 1):
                t0 = time.monotonic()
                r = self.run_sweep(d, {**os.environ, "PATH": f"{b}:{os.environ['PATH']}"})
            self.assertEqual(r.returncode, 0)
            self.assertIn("@@WARN evidence sweep failed or timed out after 1s", r.stdout)
            self.assertLess(time.monotonic() - t0, 4)

    def test_removes_only_directories_older_than_the_ttl(self):
        with tempfile.TemporaryDirectory() as d:
            ev = Path(d) / "evidence"
            for name, age_days in (("old", SL.EVIDENCE_TTL_DAYS + 3), ("young", 1)):
                (ev / name).mkdir(parents=True)
                (ev / name / "x.log").write_text("x", encoding="utf-8")
                t = time.time() - age_days * 86400
                os.utime(ev / name, (t, t))
            r = self.run_sweep(d)
            self.assertEqual((r.returncode, r.stdout), (0, ""))
            self.assertEqual(sorted(p.name for p in ev.iterdir()), ["young"])

    def test_missing_directory_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.run_sweep(d)
            self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_both_setups_run_the_same_sweep_helper(self):
        sweep = SL.evidence_sweep_script()
        self.assertIn(sweep, SL.precheck_setup_script("main", "t"))
        self.assertIn(sweep, SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40))
        self.assertIn(f"-mtime +{SL.EVIDENCE_TTL_DAYS}", sweep)


if __name__ == "__main__":
    unittest.main()
