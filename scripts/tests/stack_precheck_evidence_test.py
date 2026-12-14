"""#188: an ejecting pre-check keeps its failure evidence. Behavioural: the awk extractor runs on a pytest-shaped log,
the remote scripts run in real bash with a stub `python`, ssh/state/retire are fakes."""
import contextlib, importlib.machinery, importlib.util, io, json, os, subprocess, tempfile, unittest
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


def awk(log, cap=60):
    return subprocess.run(["awk", "-v", f"cap={cap}", SL.FBLK_AWK], input=log, capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout.splitlines()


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

    def test_cap_comes_from_the_env_backed_constant(self):
        self.assertIn(f"cap={SL.FAILURE_LINES}", SL.fblk_function())
        self.assertEqual(SL.FAILURE_LINES, 60)


class RemoteScripts(unittest.TestCase):
    """The real remote bash with a stub `python` that prints LOG and exits with $FAKE_RC."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        b = self.tmp / "bin"
        b.mkdir()
        (self.tmp / "log").write_text(LOG, encoding="utf-8")
        for name, body in (("python", f'case "$*" in "-m pytest"*) cat {self.tmp}/log; exit "$FAKE_RC";; '
                                      f'"-c import xdist"*) exit 1;; esac; exit 0'),
                           ("ionice", 'shift; exec "$@"')):
            (b / name).write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf-8")
            (b / name).chmod(0o755)
        self.env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}"}

    def bash(self, script, rc):
        pre = f'R="{self.tmp}/root"; W="$R/work/t1"; mkdir -p "$R/work" "$W.bt"; cd "{self.tmp}"\n'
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

    def test_targeted_passing_groups_remove_their_logs(self):
        out = self.groups(0)
        self.assertNotIn("@@EVID", out)
        self.assertFalse(self.evidence().exists())
        self.assertEqual(list((self.tmp / "root" / "work").glob("t1.*.log")), [])


EVID = "@@EVID /home/u/side-test/precheck/evidence/targeted-7-abc12345"
OUT = "\n".join(["@@SEL 1", "@@GROUP . rc=1 n=1", "@@FAIL FAILED a/x_test.py::test_adds_numbers - assert 3 == 4",
                 "@@FBLK ___ test_adds_numbers ___", "@@FBLK E       assert 3 == 4", EVID, "@@PYTEST rc=1 seconds=2"])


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
        self.assertEqual(rec["block"], ["___ test_adds_numbers ___", "E       assert 3 == 4"])
        self.assertEqual((rec["evidence"], rec["tag"]), (EVID.split()[1], "targeted-7-abc12345"))

    def test_full_precheck_ejection_is_stored_under_the_attributed_pr(self):
        st = {"branch": "stack/x", "prs": [{"pr": 7}]}
        full = OUT.replace("@@SEL 1", "@@REF " + "a" * 40) + "\n@@AUDIT rc=0 seconds=1\n"
        with mock.patch.object(SL, "ssh_run", return_value=(1, full)), \
                mock.patch.object(SL, "member_files", return_value={7: {"a/x_test.py"}}), \
                contextlib.redirect_stdout(self.out):
            self.assertFalse(SL.run_precheck("stack/x", st))
        self.assertEqual(st["ejections"]["7"]["block"][1], "E       assert 3 == 4")
        self.assertEqual(st["ejections"]["7"]["tag"], "targeted-7-abc12345")
        self.assertIn("pytest log kept on the pre-check host", self.out.getvalue())
        SL.save.assert_called()

    def test_build_state_carries_the_targeted_ejections(self):
        self.targeted()
        self.assertEqual(SL.ejections_state()["7"]["tag"], "targeted-7-abc12345")


class RetireRemovesEvidence(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)

    def stack(self):
        rec = {"tag": "targeted-7-abc12345", "evidence": "/x/evidence/targeted-7-abc12345", "block": [], "verdict": "f"}
        return {"id": "s1", "branch": "stack/s1", "tip": "a" * 40, "ejections": {"7": rec, "8": dict(rec)}}

    def test_retire_removes_each_evidence_directory_once_with_a_bounded_call(self):
        st = self.stack()
        with mock.patch.object(SL, "ssh_run", return_value=(0, "")) as run:
            self.assertEqual(SL.retire_evidence(st), [])
        run.assert_called_once()
        self.assertIn('rm -rf -- "$HOME/side-test/precheck/evidence/targeted-7-abc12345"', run.call_args.args[0])
        self.assertEqual(run.call_args.args[1], SL.EVIDENCE_RM_TIMEOUT)
        self.assertTrue(all(r["removed"] for r in st["ejections"].values()))
        with mock.patch.object(SL, "ssh_run") as again:
            SL.retire_evidence(st)
        again.assert_not_called()

    def test_failed_or_timed_out_removal_is_a_named_warning_and_is_retried_later(self):
        for effect in ((1, "denied"), subprocess.TimeoutExpired("ssh", 1)):
            st = self.stack()
            with mock.patch.object(SL, "ssh_run", side_effect=[effect]):
                warn = SL.retire_evidence(st)
            self.assertEqual(len(warn), 1)
            self.assertIn("evidence targeted-7-abc12345", warn[0])
            self.assertFalse(any(r["removed"] for r in st["ejections"].values()))

    def test_unsafe_tag_is_never_sent_to_the_host(self):
        st = self.stack()
        for r in st["ejections"].values():
            r["tag"] = "../x; rm -rf ~"
        with mock.patch.object(SL, "ssh_run") as run:
            self.assertIn("unsafe tag", SL.retire_evidence(st)[0])
        run.assert_not_called()

    def test_retire_branches_removes_evidence_only_once_every_branch_is_gone(self):
        for gone in (True, False):
            st = self.stack()
            with mock.patch.object(SL, "save"), mock.patch.object(SL, "retire_one", return_value=gone), \
                    mock.patch.object(SL, "retire_evidence", return_value=["w"]) as ev:
                warn = SL.retire_branches(st, {st["branch"]: st["tip"]}, "test")
            self.assertEqual(ev.called, gone)
            self.assertEqual(warn, ["w"] if gone else [])


if __name__ == "__main__":
    unittest.main()
