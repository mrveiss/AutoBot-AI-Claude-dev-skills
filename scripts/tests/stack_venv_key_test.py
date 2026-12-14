"""stack-land venv key (dev-skills #200): every checkout runs in a venv keyed on, and built from, its own requirements.
The shell snippet is run for real, with a fake python3 that records which requirements file it was built from."""
import importlib.machinery, importlib.util, os, re, stat, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_venv_key", "stack-land")
FAKE_PY3 = """#!/bin/bash
# fake `python3 -m venv DIR`: DIR/bin/python plus a pip that records the requirements it was asked to install
d="$3"; mkdir -p "$d/bin"; : > "$d/bin/python"; chmod +x "$d/bin/python"
printf '#!/bin/bash\\ncp requirements-ci/extra.txt "%s/built-from" 2>/dev/null\\n' "$d" > "$d/bin/pip"
echo built >> "$(dirname "$d")/builds"
chmod +x "$d/bin/pip"
"""


class VenvKey(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.root, self.bin = t / "root", t / "bin"
        (self.root / "venvs").mkdir(parents=True)
        self.bin.mkdir()
        py3 = self.bin / "python3"
        py3.write_text(FAKE_PY3)
        py3.chmod(py3.stat().st_mode | stat.S_IXUSR)

    def checkout(self, name, extra):
        d = Path(self.tmp.name) / name
        for sub in ("requirements-ci", "constraints", "autobot-slm-backend"):
            (d / sub).mkdir(parents=True)
        (d / "requirements-ci.txt").write_text("-r requirements-ci/extra.txt\n")
        (d / "requirements-ci-test.txt").write_text("pytest\n")
        (d / "requirements-ci" / "extra.txt").write_text(extra)
        (d / "constraints" / "shared.txt").write_text("x==1\n")
        (d / "autobot-slm-backend" / "requirements.txt").write_text("y\n")
        return d

    def run_in(self, checkout, tag):
        env = dict(os.environ, R=str(self.root), PATH=f"{self.bin}:{os.environ['PATH']}")
        out = subprocess.run(["bash", "-c", SL.venv_script(tag)], cwd=checkout, env=env, text=True,
                             capture_output=True, check=True).stdout
        return re.search(r"@@VENV key=(\w{16}) ", out).group(1)

    def test_members_with_different_requirements_get_different_keys_each_built_from_its_own_checkout(self):
        a = self.checkout("pr-a", "plain\n")
        b = self.checkout("pr-b", "llama-index\n")
        ka, kb = self.run_in(a, "a"), self.run_in(b, "b")
        self.assertNotEqual(ka, kb)
        self.assertEqual((self.root / "venvs" / ka / "built-from").read_text(), "plain\n")
        self.assertEqual((self.root / "venvs" / kb / "built-from").read_text(), "llama-index\n")

    def test_same_requirements_reuse_the_cached_venv_built_once(self):
        a = self.checkout("pr-a", "plain\n")
        c = self.checkout("pr-c", "plain\n")
        self.assertEqual(self.run_in(a, "a"), self.run_in(c, "c"))
        self.assertEqual((self.root / "venvs" / "builds").read_text().count("built"), 1)
        self.assertEqual(len([p for p in (self.root / "venvs").iterdir() if p.is_dir()]), 1)

    def test_targeted_script_keys_on_the_merge_ref_worktree_not_the_newest_venv(self):
        s = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40)
        self.assertNotIn("ls -dt", s)
        self.assertLess(s.index('worktree add'), s.index("sha256sum"))
        self.assertLess(s.index("sha256sum"), s.index("pytest"))
        self.assertLess(s.index("@@BUSY"), s.index("sha256sum"))      # a busy host never starts a build

    def test_guard_phase_keys_on_the_stack_tip_checkout(self):
        s = SL.precheck_setup_script("stack/tip", "g")
        self.assertLess(s.index("checkout -q --detach"), s.index("sha256sum"))
        with mock.patch.object(SL, "ssh_run", return_value=(0, "")) as ssh, \
                mock.patch.object(SL, "guard_run_script", return_value="RUN\n"):
            SL.guard_remote({"branch": "stack/tip", "base": "b", "prs": [], "diff_base": ""}, [])
        self.assertIn("stack/tip", ssh.call_args[0][0])
        self.assertIn("sha256sum", ssh.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
