"""stack-land pre-check CI parity (dev-skills #205): GITHUB_WORKSPACE, a short locked basetemp, node via `mkvenv`.
The shell is run for real, with a fake python3 whose pip either installs the node wheel or fails."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery
import importlib.util
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
# stack-land reads STACK_* knobs at import (timeouts, TTLs): load it with none of them from the ambient environment
# (#222), keeping only the sandbox state dir `_sandbox` set.
_AMBIENT = {k: v for k, v in os.environ.items() if not k.startswith("STACK_") or k == "STACK_LAND_STATE"}
ld = importlib.machinery.SourceFileLoader("sl_parity", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_parity", ld))
with mock.patch.dict(os.environ, _AMBIENT, clear=True):
    ld.exec_module(SL)

FAKE_PY3 = """#!/bin/bash
[ "$1" = -V ] && { echo "Python 3.12.1"; exit 0; }
d="$3"; mkdir -p "$d/bin"; echo built >> "$(dirname "$d")/builds"
cat > "$d/bin/python" <<PY
#!/bin/bash
case "\\$*" in *nodejs_wheel*) echo "$d/site/nodejs_wheel";; esac
exit 0
PY
cat > "$d/bin/pip" <<PIP
#!/bin/bash
case "\\$*" in */node/*) [ -z "\\$FAKE_NODE_FAIL" ] || { echo "ERROR: no matching distribution" >&2; exit 1; }
  # the real wheel's RECORD: nodejs_wheel/bin/{node,npm,npx,corepack} under site-packages, nothing in venv/bin
  mkdir -p "$d/site/nodejs_wheel/bin"; for t in node npm npx corepack; do
    f="$d/site/nodejs_wheel/bin/\\$t"; printf '#!/bin/sh\\necho v22\\n' > "\\$f"; chmod +x "\\$f"; done;; esac
exit 0
PIP
chmod +x "$d/bin/python" "$d/bin/pip"
"""


FARM = None
# The tools the parity shell and its fakes run, linked from fixed system dirs in this order: the farm never depends on
# the parent PATH's order or contents, and node/npm/npx are never in it (the fake node is the only one a test sees).
FARM_TOOLS = ("awk", "basename", "bash", "cat", "chmod", "cp", "cut", "date", "dirname", "env", "find", "flock",
              "grep", "head", "id", "ln", "mkdir", "mktemp", "mv", "nice", "readlink", "rm", "sed", "sh", "sha256sum",
              "sleep", "sort", "stat", "tail", "tee", "timeout", "touch", "tr", "uname", "wc", "xargs")
FARM_DIRS = ("/usr/local/bin", "/usr/bin", "/bin")


def setUpModule():
    global FARM, _farm_dir
    _farm_dir = tempfile.TemporaryDirectory()
    FARM = Path(_farm_dir.name)
    for tool in FARM_TOOLS:
        src = next((Path(d) / tool for d in FARM_DIRS if (Path(d) / tool).exists()), None)
        if src is None:
            raise RuntimeError(f"FARM_TOOLS: {tool} not found in {FARM_DIRS}: the hermetic tool farm is incomplete")
        (FARM / tool).symlink_to(src)


def tearDownModule():
    _farm_dir.cleanup()


class Parity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        keep = {k: os.environ[k] for k in ("PATH", "HOME", "STACK_LAND_STATE") if k in os.environ}
        env = mock.patch.dict(os.environ, keep, clear=True)       # the minimum: no ambient STACK_*, TTLs or workspace
        env.start()
        self.addCleanup(env.stop)
        t = Path(self.tmp.name)
        self.root, self.bin, self.co = t / "root", t / "bin", t / "co"
        for d in (self.root / "venvs", self.bin, self.co / "requirements-ci", self.co / "constraints"):
            d.mkdir(parents=True)
        (self.co / "requirements-ci.txt").write_text("x\n")
        (self.co / "requirements-ci-test.txt").write_text("pytest\n")
        (self.co / "requirements-ci" / "a.txt").write_text("a\n")
        (self.co / "constraints" / "s.txt").write_text("x==1\n")
        py3 = self.bin / "python3"
        py3.write_text(FAKE_PY3)
        py3.chmod(py3.stat().st_mode | stat.S_IXUSR)

    def run_sh(self, nvmrc="22\n", **extra):
        if nvmrc is not None:
            (self.co / ".nvmrc").write_text(nvmrc)
        path = f"{self.bin}:{FARM}"
        env = {"R": str(self.root), "W": str(self.co), "PATH": path, "HOME": self.tmp.name, "LANG": "C", **extra}
        shell = (SL.venv_script(100, "false")
                 + 'echo "WS=$GITHUB_WORKSPACE"; command -v node; command -v npm; command -v pip\n')
        return subprocess.run([shutil.which("bash"), "-c", shell], cwd=self.co, env=env, text=True,
                              capture_output=True)

    def test_parity_shell_is_valid_bash(self):
        sh = SL.venv_script(100, "true")
        self.assertEqual(subprocess.run([shutil.which("bash"), "-n"], input=sh, text=True).returncode, 0)

    def test_a_successful_build_puts_only_node_and_npm_on_path_and_exports_the_workspace(self):
        p = self.run_sh()
        self.assertIn(f"WS={self.co}", p.stdout)
        self.assertIn(f"{self.root}/node/{SL.NODE_WHEEL_VERSION}.bin/node", p.stdout)
        self.assertIn(f"{self.root}/node/{SL.NODE_WHEEL_VERSION}.bin/npm", p.stdout)
        self.assertNotIn("/node/", p.stdout.split("npm")[-1])         # `command -v pip` is not the node venv's
        self.assertNotIn("npx", p.stdout)                             # only node and npm are linked
        self.assertNotIn("@@WARN", p.stdout)
        req = (self.root / "node" / f"{SL.NODE_WHEEL_VERSION}.txt").read_text()
        self.assertIn(f"nodejs-wheel-binaries=={SL.NODE_WHEEL_VERSION}", req)
        self.assertEqual(len(re.findall(r"--hash=sha256:[0-9a-f]{64}", req)), len(SL.NODE_WHEEL_HASHES))

    def test_a_second_run_reuses_the_build(self):
        self.run_sh()
        self.run_sh()
        self.assertEqual((self.root / "node" / "builds").read_text().split(), ["built"])

    def test_a_failing_install_is_a_warn_with_the_last_error_line_not_an_abort(self):
        p = self.run_sh(FAKE_NODE_FAIL="1")
        self.assertIn("@@WARN node 22.20.0 not provisioned", p.stdout)
        self.assertIn("@@SETUP venv build failed", p.stdout)        # the last line mkvenv printed
        self.assertIn(f"WS={self.co}", p.stdout)                    # the script carried on
        self.assertNotIn(".bin/node", p.stdout)

    def test_the_node_build_has_its_own_budget_not_the_venv_one(self):
        sh = SL.venv_script(1500, "false")
        self.assertIn(f"b=$(({SL.NODE_BUILD_TIMEOUT}-(SECONDS-BS)))", sh)
        self.assertIn("BS=$SECONDS; bleft()", sh.split("nerr=")[1])

    def test_the_wheel_layout_the_shell_relies_on_is_the_one_its_record_lists(self):
        """RECORD of nodejs_wheel_binaries 22.20.0: nodejs_wheel/bin/{node,npm,npx,corepack}, no entry_points.txt."""
        self.assertEqual(SL.NODE_WHEEL_BIN, "nodejs_wheel")
        self.assertEqual(SL.NODE_WHEEL_TOOLS, ("node", "npm"))
        self.assertNotIn("$ND/bin/node", SL.PARITY_SH)       # the venv's own bin/ has no node

    def test_the_pinned_major_is_the_autobot_ai_nvmrc(self):
        gh = shutil.which("gh")
        if not gh:
            self.skipTest("no gh")
        # A drift guard only; the real one is the runtime @@WARN when the checkout's .nvmrc is not NODE_MAJOR.
        p = subprocess.run([gh, "api", f"repos/{SL.REPO}/contents/.nvmrc", "-H",
                            "Accept: application/vnd.github.raw"], text=True, capture_output=True, timeout=60)
        if p.returncode:
            self.skipTest("AutoBot-AI .nvmrc not readable here")
        self.assertEqual(p.stdout.strip().lstrip("v"), SL.NODE_MAJOR)

    def test_an_unsupported_nvmrc_form_is_named(self):
        p = self.run_sh(nvmrc="lts/*\n")
        self.assertIn("is not the pinned major", p.stdout)

    def test_a_leading_v_is_stripped_only_there(self):
        p = self.run_sh(nvmrc="v22\n")
        self.assertIn(".bin/node", p.stdout)

    def test_the_basetemp_is_short_guarded_and_swept_without_touching_the_current_run(self):
        bt = SL.bt_sh()
        self.assertIn("${R:?}", bt)
        self.assertIn("${BTK:?}", bt)
        (self.root / "bt" / "old").mkdir(parents=True)
        (self.root / "bt" / "g8c7d3967").mkdir()
        for n in ("old", "g8c7d3967"):
            os.utime(self.root / "bt" / n, (1, 1))
        w = self.root / "work" / "stack_20261214-1956-g8c7d3967"
        p = subprocess.run([shutil.which("bash"), "-c", f'W="{w}"; {bt}echo "$BT"'],
                           env={"PATH": str(FARM), "HOME": self.tmp.name, "R": str(self.root)}, text=True,
                           capture_output=True)
        self.assertEqual(p.stdout.strip(), f"{self.root}/bt/g8c7d3967")
        self.assertFalse((self.root / "bt" / "old").exists())
        self.assertTrue((self.root / "bt" / "g8c7d3967").exists())      # stale by age, but it is this run's own
        bad = subprocess.run([shutil.which("bash"), "-c", f'unset R; W=/x/y-z; {bt}echo hi'], text=True,
                             capture_output=True)
        self.assertNotIn("hi", bad.stdout)

    def test_the_basetemp_ttl_is_a_validated_int_with_a_floor(self):
        self.assertIn(f"-mmin +{2 * SL.PRECHECK_WALL_MIN} ", SL.bt_sh())
        with mock.patch.dict(os.environ, {"STACK_BASETEMP_TTL_MIN": "x"}):
            SL.venv_script(100, "false")                       # builders that do not sweep basetemp are unaffected
            SL.guard_run_script(["a"], [], "")
            for build in (SL.bt_sh, lambda: SL.precheck_setup_script("main", "t")):
                with self.assertRaises(SystemExit) as e:       # the one that sweeps names the variable
                    build()
                self.assertIn("STACK_BASETEMP_TTL_MIN='x' is not an integer", str(e.exception))
        with self.assertRaises(SystemExit) as e:
            with mock.patch.dict(os.environ, {"X_TTL": "abc"}):
                SL.env_minutes("X_TTL", 5, 1)
        self.assertIn("X_TTL='abc' is not an integer", str(e.exception))
        with self.assertRaises(SystemExit) as e:
            with mock.patch.dict(os.environ, {"X_TTL": "3"}):
                SL.env_minutes("X_TTL", 5, 10)
        self.assertIn("below 10 min", str(e.exception))

    def test_the_basetemp_sweep_is_bounded_and_its_failure_is_a_named_warn(self):
        self.assertIn(f"timeout {SL.EVIDENCE_RM_TIMEOUT} find", SL.bt_sh())
        self.assertIn("@@WARN basetemp sweep failed or timed out", SL.bt_sh())

    def test_the_slm_collect_scope_runs_on_the_slm_interpreter_like_ci(self):
        sh = SL.GPY_SH + 'SLM_PY=/slm/python; for p in autobot-slm-backend autobot-slm-backend/tests/x_test.py ' \
            'autobot-backend repo_tests; do gpy "$p"; done'
        out = subprocess.run([shutil.which("bash"), "-c", sh], text=True, capture_output=True).stdout.split()
        self.assertEqual(out, ["/slm/python", "/slm/python", "python", "python"])
        g = SL.guard_run_script(["a"], [], "")
        self.assertIn('GPY=$(gpy "$d") GRUN "collect:$d"', g)
        self.assertIn('"${GPY:-python}" -m pytest', g)
        self.assertIn('"$(gpy "$d")" -m pytest --collect-only', g)
        self.assertIn('for py in python "$SLM_PY"', g)

    def test_no_script_builder_puts_basetemp_under_the_work_dir(self):
        scripts = [SL.precheck_setup_script("main", "t"), SL.precheck_run_script(), SL.targeted_groups_script(),
                   SL.short_check_run_script("", 1)]
        scripts += [SL.guard_run_function(), SL.guard_run_script([], [], "")]
        for s in scripts:
            self.assertNotIn("$W.bt", s)


class ScanPasses(unittest.TestCase):
    """The attribution re-run (guard_scan_script) runs the failing ids once per interpreter: python, then $SLM_PY."""
    IDS = '("svc/b_test.py::t" "autobot-slm-backend/tests/s_test.py::t")'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.repo, self.log = d / "w", d / "log"
        for f in ("svc/b_test.py", "autobot-slm-backend/tests/s_test.py"):
            (self.repo / f).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / f).write_text("", encoding="utf-8")
        self.log.write_text("", encoding="utf-8")
        for name in ("python", "slmpy"):
            stub = d / name
            stub.write_text(f'#!/bin/bash\necho {name} >>"$LOG"\nsleep "${{{name.upper()}_SLEEP:-0}}"\n'
                            f'exit "${{{name.upper()}_RC:-0}}"\n', encoding="utf-8")
            stub.chmod(0o755)
        for c in (("init", "-q"), ("add", "-A"), ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "s")):
            subprocess.run(["git", "-C", str(self.repo), *c], check=True, capture_output=True)
        self.sha = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True,
                                  capture_output=True).stdout.strip()

    def scan(self, budget=60, ids=None, cd="", pre="", **env):
        d = Path(self.tmp.name)
        with mock.patch.object(SL, "GUARD_SCAN_TIMEOUT", budget):
            script = SL.guard_scan_script([self.sha])
        pre = (f'set -u\nR={d}/r; W={self.repo}; BT={d}/bt; SLM_PY={d}/slmpy; PATH="{d}:$PATH"; cd "$W"\n'
               f'{SL.GPY_SH}{pre}IDS={ids or self.IDS}; CD=({cd})\n')
        p = subprocess.run([shutil.which("bash"), "-s"], input=pre + script, text=True, capture_output=True,
                           env=dict(os.environ, LOG=str(self.log), **env))
        return p.stdout + p.stderr, self.log.read_text(encoding="utf-8").split()

    def test_a_pass_with_no_tests_rc5_beside_a_green_pass_is_not_a_scan_crash(self):
        out, ran = self.scan(PYTHON_RC="5")
        self.assertEqual(ran, ["python", "slmpy"])
        self.assertIn("@@STEP 0", out)
        self.assertNotIn("@@INFRA", out)

    def test_another_rc_with_no_failing_id_is_a_named_scan_crash(self):
        out, _ = self.scan(PYTHON_RC="2")          # the control: another rc with no failing id is named
        self.assertIn("@@INFRA scan-crash: step 0 pytest rc=2 with no failing id", out)

    def test_a_first_pass_that_uses_the_budget_stops_the_second(self):
        out, ran = self.scan(budget=3, PYTHON_SLEEP="20")
        self.assertEqual(ran, ["python"])          # killed by `timeout`; the SLM pass never starts
        self.assertIn("@@INFRA scan-timeout: step 0 did not finish in the attribution budget", out)

    def test_an_slm_pass_that_uses_the_budget_is_a_scan_timeout(self):
        out, ran = self.scan(budget=3, SLMPY_SLEEP="20")
        self.assertEqual(ran, ["python", "slmpy"])
        self.assertIn("@@INFRA scan-timeout: step 0 did not finish in the attribution budget", out)

    def test_a_failing_slm_id_is_attributed_with_an_sf_line(self):
        d = Path(self.tmp.name)
        (d / "slmpy").write_text('#!/bin/bash\necho slmpy >>"$LOG"\n'
                                 'echo "FAILED autobot-slm-backend/tests/s_test.py::t - x"\nexit 1\n', encoding="utf-8")
        out, ran = self.scan()
        self.assertEqual(ran, ["python", "slmpy"])
        self.assertIn("@@SF autobot-slm-backend/tests/s_test.py::t", out)
        self.assertNotIn("@@INFRA", out)

    def test_a_pass_loop_that_spends_the_budget_leaves_a_pending_collect_scope_unstarted(self):
        spend = 'timeout() { SECONDS=$((SECONDS+100)); shift; "$@"; }\n'   # the pass takes 100s of the 60s budget
        out, ran = self.scan(budget=60, ids='("svc/b_test.py::t")', cd="svc", pre=spend)
        self.assertEqual(ran, ["python"])
        self.assertIn("@@INFRA scan-timeout: step 0 collect of svc did not start", out)

    def test_both_passes_green_run_each_interpreter_once_and_report_nothing(self):
        out, ran = self.scan()
        self.assertEqual(ran, ["python", "slmpy"])
        self.assertNotIn("@@INFRA", out)
        self.assertNotIn("@@SF", out)


if __name__ == "__main__":
    unittest.main()
