"""stack-land venv key (dev-skills #200): every checkout runs in a venv keyed on, and built from, its own requirements.
The shell snippet is run for real, with a fake python3 that records which requirements file it was built from."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import time
import importlib.machinery, importlib.util, os, re, shutil, stat, subprocess, tempfile, unittest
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
# fake python3: `-V` prints a version; `-m venv DIR` makes DIR/bin/python plus a pip that records what it installs
[ "$1" = -V ] && { echo "Python ${FAKE_PYV:-3.12.1}"; exit 0; }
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
        return dict(os.environ, R=str(self.root), W=str(self.root), PATH=f"{self.bin}:{os.environ['PATH']}", **extra)

    def start(self, checkout, budget=100, slm="false", keep=None, **extra):
        with mock.patch.object(SL, "VENV_KEEP", keep or SL.VENV_KEEP):
            shell = SL.venv_script(budget, slm) + 'echo "SLM_PY=$SLM_PY"\n'
        return subprocess.Popen([shutil.which("bash"), "-c", shell], cwd=checkout, env=self.env(**extra),
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def run_in(self, checkout, tag=None, **kw):
        out = self.start(checkout, **kw).communicate()[0]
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

    def test_a_failing_slm_install_is_never_cached_and_not_retried_within_the_ttl(self):
        a = self.checkout("pr-a", "plain\n")
        p = self.start(a, slm="true", FAKE_SLM_FAIL="1")
        out = p.communicate()[0]
        self.assertEqual(p.returncode, 3)
        self.assertIn("@@SETUP venv build failed", out)
        slm = [d for d in self.dirs() if d.startswith("slm-")]
        self.assertEqual(slm, [])                                          # nothing for the next run to trust
        self.assertTrue(list((self.root / "venvs").glob("slm-*.failed")))
        builds = (self.root / "venvs" / "builds").read_text().count("built")
        p2 = self.start(a, slm="true", FAKE_SLM_FAIL="1")
        self.assertIn("@@SETUP venv build failed", p2.communicate()[0])
        self.assertEqual((self.root / "venvs" / "builds").read_text().count("built"), builds)   # skipped fast

    def test_build_timeout_is_named_and_removes_the_partial_venv(self):
        a = self.checkout("pr-a", "plain\n")
        p = self.start(a, budget=2, FAKE_PIP_SLEEP="30")
        out = p.communicate(timeout=60)[0]
        self.assertEqual(p.returncode, 3)
        self.assertIn("@@SETUP venv-build-timeout", out)
        self.assertEqual(self.dirs(), [])

    def old_venvs(self):
        for i, name in enumerate(["old1", "old2", "mid", "new"]):
            d = self.root / "venvs" / name
            d.mkdir()
            os.utime(d, (1000 + i, 1000 + i))

    def test_gc_keeps_the_n_most_recent_venvs_and_the_one_in_use(self):
        self.old_venvs()
        k = self.run_in(self.checkout("pr-a", "plain\n"), keep=2)
        self.assertEqual(self.dirs(), sorted([k, "new"]))

    def test_gc_never_removes_a_venv_another_run_holds_a_shared_lock_on(self):
        self.old_venvs()
        holder = subprocess.Popen(["flock", "-s", str(self.root / "venvs" / "old1.lock"), "sleep", "20"])
        self.addCleanup(holder.kill)
        deadline = time.time() + 5
        while not (self.root / "venvs" / "old1.lock").exists() and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)
        k = self.run_in(self.checkout("pr-a", "plain\n"), keep=1)
        self.assertIn("old1", self.dirs())                                 # in use: skipped
        self.assertNotIn("old2", self.dirs())                              # idle and old: removed
        self.assertIn(k, self.dirs())

    def test_gc_leaves_lock_files_in_place(self):
        self.old_venvs()
        self.run_in(self.checkout("pr-a", "plain\n"), keep=1)
        self.assertTrue((self.root / "venvs" / "old2.lock").exists())

    def test_the_keyed_slm_venv_replaces_the_legacy_unkeyed_one(self):
        legacy = self.root / "venvs" / "slm" / "bin"
        legacy.mkdir(parents=True)
        (legacy / "python").write_text("#!/bin/bash\n")
        out = self.start(self.checkout("pr-a", "plain\n"), slm="true").communicate()[0]
        self.assertRegex(out, r"SLM_PY=\S+/venvs/slm-\w{16}/bin/python")
        self.assertNotIn("/venvs/slm/bin/python", out)

    def test_the_python_version_is_part_of_the_key(self):
        a = self.checkout("pr-a", "plain\n")
        self.assertNotEqual(self.run_in(a, FAKE_PYV="3.12.1"), self.run_in(a, FAKE_PYV="3.13.0"))

    def test_unreadable_requirements_fail_loudly_never_hash_an_empty_set(self):
        a = self.checkout("pr-a", "plain\n")
        (a / "requirements-ci-test.txt").unlink()
        p = self.start(a)
        self.assertIn("@@SETUP requirements-unreadable", p.communicate()[0])
        self.assertEqual(p.returncode, 3)

    def test_a_sentinel_without_a_working_python_is_not_trusted(self):
        a = self.checkout("pr-a", "plain\n")
        k = self.run_in(a)
        (self.root / "venvs" / k / "bin" / "python").unlink()
        self.assertEqual(self.run_in(a), k)
        self.assertEqual((self.root / "venvs" / "builds").read_text().count("built"), 2)

    def test_missing_flock_is_a_named_setup_error(self):
        a = self.checkout("pr-a", "plain\n")
        env = dict(self.env(), PATH=str(self.bin))
        p = subprocess.run([shutil.which("bash"), "-c", SL.venv_script(100)], cwd=a, env=env, text=True,
                           capture_output=True)
        self.assertIn("@@SETUP flock-missing", p.stdout)
        self.assertEqual(p.returncode, 3)

    def test_the_build_budget_fits_inside_the_ssh_slack_checked_per_run_not_at_import(self):
        self.assertLessEqual(SL.VENV_BUILD_TIMEOUT + SL.NODE_BUILD_TIMEOUT + SL.TARGETED_OVERHEAD
                             + 2 * SL.SERVICES_TIMEOUT + SL.TARGETED_SSH_MARGIN,
                             SL.TARGETED_SSH_SLACK)       # the margin stays unused
        floor = (2 * SL.TARGETED_FETCH_TIMEOUT + (SL.VENV_STEPS + SL.NODE_VENV_STEPS) * SL.VENV_KILL_GRACE)
        self.assertGreaterEqual(SL.TARGETED_OVERHEAD, floor)
        SL.check_targeted_budget()
        with mock.patch.object(SL, "VENV_BUILD_TIMEOUT", 590), self.assertRaises(SystemExit) as e:
            SL.targeted_one(7)
        self.assertEqual(e.exception.code, 2)
        slack = (SL.VENV_BUILD_TIMEOUT + SL.NODE_BUILD_TIMEOUT + SL.TARGETED_OVERHEAD
                 + 2 * SL.SERVICES_TIMEOUT)                                              # fits, but leaves no margin
        with mock.patch.object(SL, "TARGETED_SSH_SLACK", slack), self.assertRaises(SystemExit):
            SL.check_targeted_budget()

    def test_the_targeted_fetches_are_bounded(self):
        s = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40)
        self.assertEqual(s.count(f"timeout {SL.TARGETED_FETCH_TIMEOUT} git -C"), 2)

    def test_a_timed_out_build_is_negative_cached_with_a_short_ttl(self):
        a = self.checkout("pr-a", "plain\n")
        first = self.start(a, budget=2, FAKE_PIP_SLEEP="30").communicate(timeout=60)[0]
        self.assertIn("@@SETUP venv-build-timeout", first)
        self.assertTrue(list((self.root / "venvs").glob("*.timedout")))
        builds = (self.root / "venvs" / "builds").read_text().count("built")
        p = self.start(a)                                        # a fast, healthy pip: still skipped inside the TTL
        self.assertIn("@@SETUP venv-build-timeout (the same build timed out", p.communicate(timeout=60)[0])
        self.assertEqual((self.root / "venvs" / "builds").read_text().count("built"), builds)

    def test_gc_removes_the_failed_marker_of_a_removed_venv_and_never_removes_a_lock_file(self):
        self.old_venvs()
        v = self.root / "venvs"
        (v / "old1.failed").write_text("")
        orphan, held = v / "gone.lock", v / "held.lock"
        for f in (orphan, held):
            f.write_text("")
            os.utime(f, (1000, 1000))
        holder = subprocess.Popen(["flock", "-s", str(held), "sleep", "20"])
        self.addCleanup(holder.kill)
        time.sleep(0.5)
        self.run_in(self.checkout("pr-a", "plain\n"), keep=1)
        self.assertFalse((v / "old1.failed").exists())
        self.assertTrue(orphan.exists())                    # lock files are never removed
        self.assertTrue(held.exists())

    def test_a_fetch_timeout_is_a_named_non_ejecting_skip(self):
        s = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40)
        self.assertEqual(s.count("@@SKIP fetch-timeout"), 2)
        self.assertEqual(SL.targeted_verdict("@@SKIP fetch-timeout\n")[0], "skipped fetch-timeout")

    def test_setup_errors_map_to_named_non_ejecting_verdicts(self):
        for name in ("flock-missing", "requirements-unreadable", "python3-missing"):
            self.assertEqual(SL.targeted_verdict(f"@@SETUP {name}\n")[0], f"skipped {name}")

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


class BootstrapIsPinned(unittest.TestCase):                      # #207
    def script(self):
        return SL.venv_script(600)

    def test_the_bootstrap_installs_hashed_exact_versions_never_an_unpinned_upgrade(self):
        s = self.script()
        self.assertNotIn("--upgrade", s)
        self.assertIn("--require-hashes --no-deps", s)
        for req, digest in SL.VENV_BOOTSTRAP:
            self.assertRegex(req, r"^[A-Za-z0-9_.-]+==\d+(\.\d+)*$")
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            self.assertIn(f"{req} --hash=sha256:{digest}", s)
        self.assertEqual({r.split("==")[0] for r, _ in SL.VENV_BOOTSTRAP}, {"pip", "setuptools", "wheel", "packaging"})

    def test_the_script_is_valid_shell(self):
        r = subprocess.run(["bash", "-n"], input=self.script(), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
