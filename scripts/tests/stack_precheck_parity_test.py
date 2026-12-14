"""stack-land pre-check CI parity (dev-skills #205): GITHUB_WORKSPACE, a short locked basetemp, node via `mkvenv`.
The shell is run for real, with a fake python3 whose pip either installs the node wheel or fails."""
import importlib.machinery
import importlib.util
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("sl_parity", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_parity", ld))
ld.exec_module(SL)

FAKE_PY3 = """#!/bin/bash
[ "$1" = -V ] && { echo "Python 3.12.1"; exit 0; }
d="$3"; mkdir -p "$d/bin"; : > "$d/bin/python"; chmod +x "$d/bin/python"
echo built >> "$(dirname "$d")/builds"
cat > "$d/bin/pip" <<PIP
#!/bin/bash
case "\\$*" in */node/*) [ -z "\\$FAKE_NODE_FAIL" ] || { echo "ERROR: no matching distribution" >&2; exit 1; }
  printf '#!/bin/sh\\necho v22\\n' > "$d/bin/node"; cp "$d/bin/node" "$d/bin/npm"
  chmod +x "$d/bin/node" "$d/bin/npm";;
esac
exit 0
PIP
chmod +x "$d/bin/pip"
"""


class Parity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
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
        farm = Path(self.tmp.name) / "farm"           # every host tool but node/npm/npx: the stub's is the only node
        farm.mkdir(exist_ok=True)
        for tool in os.listdir("/usr/bin"):
            if tool not in ("node", "npm", "npx") and not os.path.lexists(farm / tool):
                (farm / tool).symlink_to(f"/usr/bin/{tool}")
        path = f"{self.bin}:{farm}"
        env = dict(os.environ, R=str(self.root), W=str(self.co), PATH=path, **extra)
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

    def test_an_unsupported_nvmrc_form_is_named(self):
        p = self.run_sh(nvmrc="lts/*\n")
        self.assertIn("is not the pinned major", p.stdout)

    def test_a_leading_v_is_stripped_only_there(self):
        p = self.run_sh(nvmrc="v22\n")
        self.assertIn(".bin/node", p.stdout)

    def test_the_basetemp_is_short_guarded_and_swept_without_touching_the_current_run(self):
        bt = SL.BT_SH
        self.assertIn("${R:?}", bt)
        self.assertIn("${BTK:?}", bt)
        (self.root / "bt" / "old").mkdir(parents=True)
        (self.root / "bt" / "g8c7d3967").mkdir()
        for n in ("old", "g8c7d3967"):
            os.utime(self.root / "bt" / n, (1, 1))
        w = self.root / "work" / "stack_20261214-1956-g8c7d3967"
        p = subprocess.run([shutil.which("bash"), "-c", f'W="{w}"; {bt}echo "$BT"'],
                           env=dict(os.environ, R=str(self.root)), text=True, capture_output=True)
        self.assertEqual(p.stdout.strip(), f"{self.root}/bt/g8c7d3967")
        self.assertFalse((self.root / "bt" / "old").exists())
        self.assertTrue((self.root / "bt" / "g8c7d3967").exists())      # stale by age, but it is this run's own
        bad = subprocess.run([shutil.which("bash"), "-c", f'unset R; W=/x/y-z; {bt}echo hi'], text=True,
                             capture_output=True)
        self.assertNotIn("hi", bad.stdout)

    def test_no_script_builder_puts_basetemp_under_the_work_dir(self):
        scripts = [SL.precheck_setup_script("main", "t"), SL.precheck_run_script(), SL.targeted_groups_script(),
                   SL.short_check_run_script("", 1)]
        scripts += [SL.guard_run_function(), SL.guard_run_script([], [], "")]
        for s in scripts:
            self.assertNotIn("$W.bt", s)


if __name__ == "__main__":
    unittest.main()
