"""stack-land sidepiece pre-check (dev-skills #152): pass -> dispatch; fail -> no dispatch, every failure listed;
unreachable -> refuse without --no-precheck. ssh is mocked."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, os, subprocess, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_precheck", "stack-land")
ENV = {"SIDE_TEST_HOST": "h", "SIDE_TEST_USER": "u", "SIDE_TEST_KEY": "k"}
GREEN = "@@REF " + "a" * 40 + "\n@@VENV seconds=3\n@@PYTEST rc=0 seconds=120 xdist=-n auto\n@@AUDIT rc=0 seconds=20\n"
RED = ("@@REF " + "b" * 40 + "\n@@PYTEST rc=1 seconds=130 xdist=-n auto\n"
       "@@FAIL FAILED repo_tests/reach_roots_record_18808_test.py::test_record - stale\n"
       "@@FAIL FAILED repo_tests/one_comment_stripper_17941_test.py::test_x - boom\n"
       "@@PTAIL 2 failed, 900 passed\n@@AUDIT rc=1 seconds=25\n@@ATAIL unmounted autobot-backend/api/new_router.py\n")
ST = {"id": "s1", "branch": "stack/s1", "tip": "t" * 40, "base": "m" * 40, "ours": False, "prs": [
    {"pr": 11, "head": "h11"}, {"pr": 12, "head": "h12"}]}
FILES = {"h11": "repo_tests/reach_roots_record_18808_test.py\n", "h12": "autobot-backend/api/new_router.py\n"}


def fake_git(*a, check=False):
    return 0, FILES.get(a[-1].split("...")[-1], ""), ""


class Pass(unittest.TestCase):
    def setUp(self):
        _sandbox.fake_ledger(self, SL, files=True)

    def test_pass_dispatches(self):
        st = dict(ST, precheck=True)
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "ssh_run", return_value=(0, GREEN)), \
                mock.patch.object(SL, "git", fake_git), mock.patch("builtins.print"):
            self.assertTrue(SL.gate_precheck(st))

    def test_finish_build_dispatches_on_pass(self):
        st = dict(ST, precheck=True, run_id=None)
        with mock.patch.object(SL, "gate_precheck", return_value=True), \
                mock.patch.object(SL, "dispatch_metadata", return_value=[]), \
                mock.patch.object(SL, "git"), mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "supersede_older", return_value=[]), \
                mock.patch.object(SL, "STATE", Path("/tmp")), mock.patch("builtins.print"), \
                mock.patch.object(SL, "dispatch_stack", return_value=9) as d:
            SL.finish_build(dict(st, prs=[dict(p, merge_sha="m" * 40, tree="t" * 40) for p in ST["prs"]]), False)
        d.assert_called_once()


class Fail(unittest.TestCase):
    def test_fail_blocks_dispatch_and_lists_every_failure_with_members(self):
        st = dict(ST, precheck=True, run_id=None)
        full = dict(st, prs=[dict(p, merge_sha="m" * 40, tree="t" * 40) for p in ST["prs"]])
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "ssh_run", return_value=(1, RED)), \
                mock.patch.object(SL, "dispatch_metadata", return_value=[]), mock.patch.object(SL, "git", fake_git), \
                mock.patch.object(SL, "save"), mock.patch.object(SL, "STATE", Path("/tmp")), \
                mock.patch.object(SL, "dispatch_stack") as d, mock.patch("builtins.print") as pr:
            with self.assertRaises(SystemExit) as cm:
                SL.finish_build(full, False)
        d.assert_not_called()
        self.assertEqual(cm.exception.code, 3)
        out = "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args)
        self.assertIn("PRECHECK FAILED", out)
        self.assertIn("one_comment_stripper_17941_test", out)       # both failures, not just the first
        self.assertIn("reach_roots_record_18808_test", out)
        self.assertIn("attributed to #11", out)
        self.assertIn("attributed to #12", out)

    def test_script_runs_everything_without_x(self):
        s = SL.precheck_setup_script("main", "t") + SL.precheck_run_script()
        self.assertNotRegex(s, r"pytest[^\n]* -x\b")
        self.assertIn("repo_tests -q -p no:cacheprovider", s)
        self.assertIn('--basetemp="$BT"', s)                      # #175: disk, not the host tmpfs
        self.assertIn('"$BT"', SL.precheck_setup_script("main", "t").split("trap")[1].split("EXIT")[0])
        self.assertIn("_gate-api-wiring.yml", s)                  # #258: the audit is read from the workflow
        self.assertNotIn("--dead-surface", s)                     # ... never copied here

    def test_the_precheck_shell_has_what_a_ci_runner_has(self):
        """#205: GITHUB_WORKSPACE, node at the .nvmrc major, and a basetemp short enough for an AF_UNIX path."""
        s = SL.precheck_setup_script("main", "t")
        self.assertIn('export GITHUB_WORKSPACE="${W:?}"', s)
        self.assertIn(f"nodejs-wheel-binaries=={SL.NODE_WHEEL_VERSION}", s)
        self.assertIn('BT="${R:?}/bt/${BTK:?}"', s)
        self.assertNotIn('$W.bt', s + SL.precheck_run_script())    # under $W the socket path is ~125 bytes, limit 107

    def test_audit_failure_alone_fails(self):
        res = SL.parse_precheck(GREEN.replace("@@AUDIT rc=0", "@@AUDIT rc=1"))
        with mock.patch("builtins.print"):
            self.assertFalse(SL.precheck_report(res, {}))


class Unreachable(unittest.TestCase):
    def test_ssh_failure_refuses_exit_4(self):
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "ssh_run", return_value=(255, "no route")):
            with self.assertRaises(SystemExit) as cm:
                SL.precheck_reachable()
        self.assertEqual(cm.exception.code, 4)

    def test_the_refusal_never_names_the_configured_host(self):
        env = {"SIDE_TEST_HOST": "secret-host.example", "SIDE_TEST_USER": "ssh-user", "SIDE_TEST_KEY": "k"}
        with mock.patch.dict(os.environ, env), mock.patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            with self.assertRaises(SystemExit):
                SL.precheck_unreachable("ssh rc=255: ssh-user@secret-host.example: Permission denied")
        self.assertNotIn("secret-host", err.getvalue())
        self.assertNotIn("ssh-user", err.getvalue())

    def test_missing_env_refuses(self):
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(SystemExit) as cm:
            SL.run_precheck("main")
        self.assertEqual(cm.exception.code, 4)

    def test_build_refuses_unreachable_without_flag_before_building(self):
        with mock.patch.object(SL, "plan_prs", return_value=([(1, "h")], "")), \
                mock.patch.object(SL, "precheck_reachable", side_effect=SystemExit(4)), \
                mock.patch.object(SL, "ensure_scratch") as es:
            with self.assertRaises(SystemExit):
                SL.cmd_build([1], 8, False, True)
        es.assert_not_called()

    def test_precheck_is_opt_in_by_default(self):
        self.assertFalse(SL.cmd_build.__defaults__[0])
        with mock.patch.object(SL, "run_precheck") as rp:
            self.assertTrue(SL.gate_precheck(dict(ST)))
        rp.assert_not_called()
        self.assertIn("--precheck", SL.build_parser().format_help())
        a = SL.build_parser().parse_args(["--build", "--no-precheck", "1"])
        self.assertTrue(a.no_precheck)

    def test_unrequested_precheck_dispatches_with_note(self):
        with mock.patch("builtins.print") as pr, mock.patch.object(SL, "run_precheck") as rp:
            self.assertTrue(SL.gate_precheck(dict(ST, precheck=False)))
        rp.assert_not_called()
        self.assertIn("not requested", str(pr.call_args))

    def test_ssh_timeout_is_unreachable(self):
        with mock.patch.dict(os.environ, ENV), mock.patch.object(
                SL, "ssh_run", side_effect=subprocess.TimeoutExpired("ssh", 1)):
            with self.assertRaises(SystemExit) as cm:
                SL.run_precheck("main")
        self.assertEqual(cm.exception.code, 4)


class Busy(unittest.TestCase):
    def test_guard_checks_load_memory_and_runner_jobs(self):
        g = SL.guard_script()
        for needle in ("/proc/loadavg", "MemAvailable", "@@BUSY", "exit 5"):
            self.assertIn(needle, g)
        self.assertNotIn("Runner[.]Worker", g)      # #257: a CI job alone never refuses
        with mock.patch.object(SL, "PRECHECK_REFUSE_ON_RUNNER", True):
            self.assertIn("Runner[.]Worker", SL.guard_script())
        setup = SL.precheck_setup_script("main", "t")
        self.assertLess(setup.index("@@BUSY"), setup.index("clone"))

    def test_guard_defaults_are_hardware_only(self):
        self.assertEqual(SL.PRECHECK_MAX_LOAD, "1.0")
        self.assertEqual(SL.PRECHECK_MIN_MEM_MB, 6144)
        self.assertFalse(SL.PRECHECK_REFUSE_ON_RUNNER)

    def test_precheck_root_is_validated_before_it_reaches_rm(self):
        self.assertEqual(SL.checked_precheck_root("side-test/precheck"), "side-test/precheck")
        for bad in ("", "  ", "/", "/etc", "a/../b", "..", "~/x", "a b", "a;rm", "a$(x)", "a\nb"):
            with self.assertRaises(SystemExit, msg=bad):
                SL.checked_precheck_root(bad)

    def test_refusal_names_no_host(self):
        with mock.patch.dict(os.environ, {"SIDE_TEST_HOST": "box1"}), mock.patch("builtins.print") as pr:
            with self.assertRaises(SystemExit):
                SL.refuse_busy("load 20 on 12 cpus;")
        self.assertNotIn("sidepiece", str(pr.call_args_list))

    def test_pytest_is_niced_and_xdist_capped(self):
        s = SL.precheck_setup_script("main", "t") + SL.precheck_run_script()
        self.assertIn("renice -n 19", s)
        self.assertIn("nice -n 19 python -m pytest", s)
        self.assertNotIn("-n auto", s)

    def test_busy_host_refuses_before_building(self):
        busy = (5, "@@BUSY CI runner job active;\n")
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "ssh_run", return_value=busy):
            with self.assertRaises(SystemExit) as cm:
                SL.precheck_reachable()
        self.assertEqual(cm.exception.code, SL.INFRA_RC)

    def test_busy_host_refuses_run_and_dispatches_nothing(self):
        busy = (5, "@@BUSY load 20 on 12 cpus;\n")
        with mock.patch.dict(os.environ, ENV), mock.patch.object(SL, "ssh_run", return_value=busy), \
                mock.patch.object(SL, "dispatch_stack") as d:
            with self.assertRaises(SystemExit) as cm:
                SL.run_precheck("main")
        self.assertEqual(cm.exception.code, SL.INFRA_RC)
        d.assert_not_called()

    def test_timeout_is_reported_as_timed_out(self):
        res = SL.parse_precheck("@@PYTEST rc=124 seconds=1500 xdist=x\n@@AUDIT rc=0 seconds=60\n")
        with mock.patch("builtins.print") as pr:
            self.assertFalse(SL.precheck_report(res, {}))
        self.assertIn("TIMED OUT", "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args))


class PrecheckOnly(unittest.TestCase):
    def test_exit_codes(self):
        with mock.patch.object(SL, "run_precheck", return_value=True):
            self.assertEqual(SL.cmd_precheck_only("main"), 0)
        with mock.patch.object(SL, "run_precheck", return_value=False):
            self.assertEqual(SL.cmd_precheck_only("main"), 3)

    def test_setup_failure_exits_3(self):
        with mock.patch.dict(os.environ, ENV), \
                mock.patch.object(SL, "ssh_run", return_value=(3, "@@SETUP ref x not found\n")):
            with self.assertRaises(SystemExit) as cm:
                SL.run_precheck("x")
        self.assertEqual(cm.exception.code, 3)


if __name__ == "__main__":
    unittest.main()
