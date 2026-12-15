"""Guard: no stack test may write the live stack state dir; stack-land honours STACK_LAND_STATE. Pure."""
import _sandbox
import importlib.machinery, importlib.util, unittest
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

    def test_real_state_dir_listing_is_unchanged(self):
        self.assertEqual(_sandbox.test_written(), [])


class Detector(unittest.TestCase):
    def test_a_leaked_fixture_name_is_flagged_and_a_live_stack_id_is_not(self):
        with mock.patch.object(_sandbox, "snapshot", return_value={
                "s1.json": 1, ".untested-main": 1, "20261215-1426.json": 1, "20261215-1426-s1.json": 1,
                ".lock": 1, "_scratch": 1}):
            self.assertEqual(_sandbox.test_written(), ["s1.json", ".untested-main", "20261215-1426-s1.json"])

    def test_a_rewrite_of_a_pre_existing_file_is_flagged(self):
        before = dict(_sandbox.REAL_BEFORE)
        with mock.patch.object(_sandbox, "REAL_BEFORE", {**before, "keep.json": 1}), \
                mock.patch.object(_sandbox, "snapshot", return_value={**before, "keep.json": 2}):
            self.assertEqual(_sandbox.test_written(), ["keep.json"])


class ZzRealStateUntouchedAfterSuite(unittest.TestCase):
    """Runs last in a full discover (alphabetical): every earlier test has finished writing by now."""
    def test_real_state_dir_listing_is_unchanged_after_the_suite(self):
        self.assertEqual(_sandbox.test_written(), [])


if __name__ == "__main__":
    unittest.main()
