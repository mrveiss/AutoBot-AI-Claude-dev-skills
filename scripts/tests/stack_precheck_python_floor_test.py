"""#273: the pre-check interpreter meets the merge tree's `.python-version` floor (PYSEL_SH, run under bash with fake
interpreters on PATH); #271: a scratch clone that failed mid-way is never trusted by ensure_scratch."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, os, shutil, stat, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("sl_pyfloor", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_pyfloor", ld))
ld.exec_module(SL)
BASH = shutil.which("bash")


def fake(path, version):
    path.write_text(f'#!/bin/bash\n[ "$1" = -V ] && {{ echo "Python {version}"; exit 0; }}\n'
                    'd="$3"; mkdir -p "$d/bin"; : > "$d/bin/python"; chmod +x "$d/bin/python"\n'
                    'printf "#!/bin/bash\\nexit 0\\n" > "$d/bin/pip"; chmod +x "$d/bin/pip"\n'
                    'echo "$0" > "$(dirname "$d")/built-with"\n', encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class PythonFloor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.bin, self.co = t / "bin", t / "co"
        self.bin.mkdir()
        self.co.mkdir()
        self.tools = t / "tools"          # the host tools the snippets call, and no python
        self.tools.mkdir()
        for n in ("bash", "sed", "head", "tail", "sort", "cat", "cut", "sha256sum", "flock", "mkdir", "rm", "find",
                  "timeout", "touch", "ls", "tr", "dirname", "env", "sleep", "cp", "chmod"):
            if shutil.which(n):
                (self.tools / n).symlink_to(shutil.which(n))

    def run_sh(self, floor, tail='echo "PY3=$PY3"\n'):
        if floor:
            (self.co / ".python-version").write_text(floor + "\n", encoding="utf-8")
        path = f"{self.bin}:{self.tools}"
        r = subprocess.run([BASH, "-c", SL.PYSEL_SH + tail], cwd=self.co, env={"PATH": path}, text=True,
                           capture_output=True)
        return r.returncode, r.stdout

    def test_the_floor_interpreter_is_picked_over_an_older_python3(self):
        fake(self.bin / "python3", "3.13.15")
        fake(self.bin / "python3.14", "3.14.1")
        self.assertEqual(self.run_sh("3.14"), (0, "PY3=python3.14\n"))

    def test_a_plain_python3_that_meets_the_floor_is_used(self):
        fake(self.bin / "python3", "3.14.2")
        self.assertEqual(self.run_sh("3.14"), (0, "PY3=python3\n"))

    def test_no_interpreter_meeting_the_floor_is_a_setup_verdict_not_a_member_failure(self):
        fake(self.bin / "python3", "3.13.15")
        rc, out = self.run_sh("3.14")
        self.assertEqual((rc, out), (3, "@@SETUP python-floor-missing\n"))
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped python-floor-missing")
        self.assertEqual(SL.parse_precheck(out)["setup"], ["python-floor-missing"])

    def test_a_3_9_host_is_refused_for_a_3_14_floor_numerically_not_as_strings(self):
        fake(self.bin / "python3", "3.9.18")                # "3.9" > "3.14" as a string
        rc, out = self.run_sh("3.14")
        self.assertEqual((rc, out), (3, "@@SETUP python-floor-missing\n"))

    def test_an_unparsable_floor_is_a_named_setup_verdict_not_a_silent_fallback(self):
        fake(self.bin / "python3", "3.14.1")
        for floor in ("cpython-3.14", "3.x", "system"):
            rc, out = self.run_sh(floor)
            self.assertEqual((rc, out), (3, "@@SETUP python-floor-unparsable\n"), floor)
        self.assertEqual(SL.targeted_verdict(out)[0], "skipped python-floor-unparsable")
        self.assertEqual(self.run_sh("3.14.1"), (0, "PY3=python3\n"))      # a full N.N.N pin parses

    def test_no_python_at_all_stays_python3_missing(self):
        self.assertEqual(self.run_sh("3.14"), (3, "@@SETUP python3-missing\n"))

    def test_no_floor_file_keeps_plain_python3(self):
        fake(self.bin / "python3", "3.9.1")
        self.assertEqual(self.run_sh(None), (0, "PY3=python3\n"))

    def test_the_venv_is_built_with_the_chosen_interpreter_and_the_key_hashes_its_version(self):
        keys = []
        for v in ("3.14.1", "3.14.2"):
            fake(self.bin / "python3.14", v)
            fake(self.bin / "python3", "3.13.15")
            (self.co / "requirements-ci.txt").write_text("x\n", encoding="utf-8")
            (self.co / "requirements-ci-test.txt").write_text("y\n", encoding="utf-8")
            (self.co / "constraints").mkdir(exist_ok=True)
            (self.co / "constraints" / "c.txt").write_text("z\n", encoding="utf-8")
            (self.co / "requirements-ci").mkdir(exist_ok=True)
            (self.co / "requirements-ci" / "a.txt").write_text("a\n", encoding="utf-8")
            root = Path(self.tmp.name) / ("root" + v)
            (root / "venvs").mkdir(parents=True)
            (self.co / ".python-version").write_text("3.14\n", encoding="utf-8")
            r = subprocess.run([BASH, "-c", SL.venv_script(60, "false") + 'echo "SLM_PY=$SLM_PY"\n'], cwd=self.co,
                               env={"PATH": f"{self.bin}:{self.tools}", "R": str(root), "W": str(root)}, text=True,
                               capture_output=True)
            key = [ln for ln in r.stdout.splitlines() if ln.startswith("@@VENV")][0]
            self.assertTrue((root / "venvs" / key.split()[1][4:] / ".complete").exists(), r.stdout + r.stderr)
            self.assertTrue((root / "venvs" / "built-with").read_text(encoding="utf-8").strip().endswith("python3.14"))
            keys.append(key.split()[1])
        self.assertNotEqual(keys[0], keys[1])       # 3.14.1 vs 3.14.2: the interpreter actually used is hashed

    def test_one_snippet_serves_both_scripts_and_no_bare_python3_venv_remains(self):
        full = SL.precheck_setup_script("main", "t")
        tgt = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40, fe_changed=["autobot-frontend/a.ts"])
        self.assertNotIn("python3 -m venv", full + tgt)
        self.assertNotIn('python3 -I -c "$FESCAN"', tgt)
        self.assertIn('"$PY3" -I -c "$FESCAN"', tgt)
        self.assertIn("python-floor-missing", full)
        self.assertEqual(SL.VENV_SH.count("python-floor-missing"), 0)    # defined once, in PYSEL_SH


class FailedClone(unittest.TestCase):
    def test_a_failed_clone_leaves_nothing_ensure_scratch_trusts_and_the_next_run_clones_again(self):
        calls = []

        class PC:
            def sh(self, *a, timeout=None):
                return "file:///src"

            def sh_rc(self, *a, timeout=None):
                if a[:2] == ("git", "clone"):
                    calls.append(a)
                    dest = Path(a[-1])
                    (dest / ".git").mkdir(parents=True)             # a partial repo, no HEAD
                    return (128, "", "timed out") if len(calls) == 1 else (0, "", "")
                if "rev-parse" in a:
                    return (1, "", "") if not (Path(a[2]) / ".git" / "HEAD").exists() else (0, "", "")
                return 0, "", ""

        with tempfile.TemporaryDirectory() as d:
            scratch = Path(d) / "scratch"
            with mock.patch.object(SL, "SCRATCH", scratch), mock.patch.object(SL, "_PC", [PC()]), \
                    mock.patch.object(SL, "git", return_value=(0, "", "")):
                with self.assertRaises(SystemExit):
                    SL.ensure_scratch(fetch=False)
                self.assertFalse(scratch.exists())
                self.assertFalse(Path(d, "scratch.cloning").exists())
                (Path(d) / "scratch" / ".git").mkdir(parents=True)  # even a partial .git left by a killed run
                SL.ensure_scratch(fetch=False)
            self.assertEqual(len(calls), 2)
            self.assertTrue(scratch.exists())


    def test_a_rename_failure_is_a_named_die_and_an_unreadable_head_never_deletes(self):
        class PC:
            def __init__(self, rev):
                self.rev = rev

            def sh(self, *a, timeout=None):
                return "file:///src"

            def sh_rc(self, *a, timeout=None):
                if a[:2] == ("git", "clone"):
                    Path(a[-1]).mkdir(parents=True)
                    return 0, "", ""
                return self.rev

        with tempfile.TemporaryDirectory() as d:
            scratch = Path(d) / "scratch"
            with mock.patch.object(SL, "SCRATCH", scratch), mock.patch.object(SL, "git", return_value=(0, "", "")), \
                    mock.patch.object(SL.os, "rename", side_effect=OSError("busy")), \
                    mock.patch.object(SL, "_PC", [PC((0, "", ""))]):
                with self.assertRaises(SystemExit):         # no .git: clone, then the rename fails: named die
                    SL.ensure_scratch(fetch=False)
                self.assertFalse(Path(d, "scratch.cloning").exists())
            (scratch / ".git").mkdir(parents=True)
            with mock.patch.object(SL, "SCRATCH", scratch), mock.patch.object(SL, "_PC", [PC((128, "", "fatal: io"))]):
                with self.assertRaises(SystemExit):         # rev-parse failed for another reason: not deleted
                    SL.ensure_scratch(fetch=False)
            self.assertTrue((scratch / ".git").exists())


if __name__ == "__main__":
    unittest.main()
