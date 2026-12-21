"""Guard: no stack test may write the live stack state dir; stack-land honours STACK_LAND_STATE. Leaks are caught by an
audit hook on this process's own writes (_sandbox), not by file name. Pure."""
import _sandbox
import importlib.machinery, importlib.util, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


class StateIsolation(unittest.TestCase):
    def test_stack_land_state_is_the_sandbox(self):
        ld = importlib.machinery.SourceFileLoader("sl_iso", str(SCRIPTS / "stack-land"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_iso", ld))
        ld.exec_module(mod)
        self.assertEqual(str(mod.STATE), _sandbox.SANDBOX)
        self.assertNotEqual(mod.STATE, _sandbox.REAL_STATE)

    def test_no_write_under_the_real_state_dir_so_far(self):
        self.assertEqual(_sandbox.test_written(), [])


class Detector(unittest.TestCase):
    def setUp(self):
        saved = list(_sandbox.LEAKS)
        self.addCleanup(lambda: _sandbox.LEAKS.__setitem__(slice(None), saved))

    def test_a_write_open_under_the_real_dir_is_flagged_whatever_its_name(self):
        for name in ("anything.txt", ".untested-main", "20261215-1426.json"):
            _sandbox._hook("open", (str(_sandbox.REAL_STATE / name), "w", 0))
        self.assertEqual(len(_sandbox.test_written()), len(_sandbox.LEAKS))
        self.assertGreaterEqual(len(_sandbox.LEAKS), 3)

    def test_reads_and_writes_elsewhere_are_not_flagged(self):
        before = len(_sandbox.LEAKS)
        _sandbox._hook("open", (str(_sandbox.REAL_STATE / "a.json"), "r", os.O_RDONLY))
        _sandbox._hook("open", (str(Path(_sandbox.SANDBOX) / "a.json"), "w", 0))
        self.assertEqual(len(_sandbox.LEAKS), before)

    def test_renames_and_removes_under_the_real_dir_are_flagged(self):
        before = len(_sandbox.LEAKS)
        _sandbox._hook("os.rename", ("/tmp/x", str(_sandbox.REAL_STATE / "y")))
        _sandbox._hook("os.remove", (str(_sandbox.REAL_STATE / "z"),))
        self.assertEqual(len(_sandbox.LEAKS), before + 2)


class LiveToolInAnotherProcess(unittest.TestCase):
    """#227: a live stack-land (another process) rewriting `.untested-main` in the state dir is never a suite leak; a
    write by this process still is. The real state dir is swapped for a temp one: the live one is never touched."""
    REWRITE = ("import sys; from pathlib import Path; p = Path(sys.argv[1]) / '.untested-main'; "
               "p.write_text('a'); p.write_text('b')")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        saved = list(_sandbox.LEAKS)
        self.addCleanup(lambda: _sandbox.LEAKS.__setitem__(slice(None), saved))
        for name, value in (("_REAL", self.tmp.name), ("REAL_STATE", Path(self.tmp.name))):
            patcher = mock.patch.object(_sandbox, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_another_process_rewriting_untested_main_is_not_flagged(self):
        before = list(_sandbox.test_written())
        subprocess.run([sys.executable, "-c", self.REWRITE, self.tmp.name], check=True)
        self.assertEqual(_sandbox.test_written(), before)

    def test_this_process_writing_the_same_file_is_flagged(self):
        (Path(self.tmp.name) / ".untested-main").write_text("x", encoding="utf-8")
        self.assertEqual([p for _, p in _sandbox.test_written() if p.endswith(".untested-main")],
                         [str(Path(self.tmp.name) / ".untested-main")])


class ZzRealStateUntouchedAfterSuite(unittest.TestCase):
    """Runs last in a full discover (alphabetical): every earlier test has finished writing by now."""
    def test_no_write_under_the_real_state_dir_after_the_suite(self):
        self.assertEqual(_sandbox.test_written(), [])


if __name__ == "__main__":
    unittest.main()
