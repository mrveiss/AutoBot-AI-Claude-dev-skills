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
echo built >> "$(dirname "$d")/builds"; sleep "${FAKE_VENV_SLEEP:-0}"
cat > "$d/bin/pip" <<PIP
#!/bin/bash
[ -z "\\$FAKE_PIP_SLEEP" ] || sleep "\\$FAKE_PIP_SLEEP"
case "\\$*" in *autobot-slm-backend*) [ -z "\\$FAKE_SLM_FAIL" ] || exit 1;; esac
cp requirements-ci/extra.txt "$d/built-from" 2>/dev/null; exit 0
PIP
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

    def env(self, **extra):
        return dict(os.environ, R=str(self.root), PATH=f"{self.bin}:{os.environ['PATH']}", **extra)

    def start(self, checkout, budget=100, **extra):
        return subprocess.Popen(["bash", "-c", SL.venv_script(budget)], cwd=checkout, env=self.env(**extra),
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def run_in(self, checkout, tag=None, budget=100, **extra):
        out = self.start(checkout, budget, **extra).communicate()[0]
        return re.search(r"@@VENV key=(\w{16}) ", out).group(1)

    def dirs(self):
        return sorted(p.name for p in (self.root / "venvs").iterdir() if p.is_dir())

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
        self.assertEqual(len(self.dirs()), 1)

    def test_concurrent_runs_of_one_key_build_it_once_under_the_flock(self):
        a = self.checkout("pr-a", "plain\n")
        procs = [self.start(a, FAKE_VENV_SLEEP="1") for _ in range(2)]
        outs = [p.communicate()[0] for p in procs]
        self.assertTrue(all("@@VENV key=" in o for o in outs))
        self.assertEqual((self.root / "venvs" / "builds").read_text().count("built"), 1)

    def test_a_failing_slm_install_is_never_cached(self):
        a = self.checkout("pr-a", "plain\n")
        p = self.start(a, FAKE_SLM_FAIL="1")
        out = p.communicate()[0]
        self.assertEqual(p.returncode, 3)
        self.assertIn("@@SETUP venv build failed", out)
        self.assertEqual(self.dirs(), [])                                  # nothing for the next run to trust
        k = self.run_in(a)                                                 # the next run rebuilds it whole
        self.assertTrue((self.root / "venvs" / k / ".complete").exists())

    def test_build_timeout_is_named_and_removes_the_partial_venv(self):
        a = self.checkout("pr-a", "plain\n")
        p = self.start(a, budget=2, FAKE_PIP_SLEEP="30")
        out = p.communicate(timeout=60)[0]
        self.assertEqual(p.returncode, 3)
        self.assertIn("@@SETUP venv-build-timeout", out)
        self.assertEqual(self.dirs(), [])

    def test_gc_keeps_the_n_most_recent_venvs_and_the_one_in_use(self):
        for i, name in enumerate(["old1", "old2", "mid", "new"]):
            d = self.root / "venvs" / name
            d.mkdir()
            os.utime(d, (1000 + i, 1000 + i))
        a = self.checkout("pr-a", "plain\n")
        with mock.patch.object(SL, "VENV_KEEP", 2):
            k = self.run_in(a)
        self.assertEqual(self.dirs(), sorted([k, "new"]))

    def test_verdicts_for_build_failures_are_named_and_never_eject(self):
        self.assertEqual(SL.targeted_verdict("@@SETUP venv build failed\n")[0], "skipped venv-build-failed")
        self.assertEqual(SL.targeted_verdict("@@SETUP venv-build-timeout\n")[0], "skipped venv-build-timeout")

    def test_targeted_script_keys_on_the_merge_ref_worktree_not_the_newest_venv(self):
        s = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40)
        self.assertNotIn('V=""; for d in $(ls -dt', s)      # the newest-venv pick is gone (the GC still lists)
        self.assertLess(s.index('worktree add'), s.index("sha256sum"))
        self.assertLess(s.index("sha256sum"), s.index("pytest"))
        self.assertIn("flock", s)
        self.assertIn("timeout -k 10", s)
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
