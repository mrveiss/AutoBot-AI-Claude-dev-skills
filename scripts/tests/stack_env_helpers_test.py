"""stack-land env_int / env_float (#212): empty or invalid falls back to the default and names the variable."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, io, os, re, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_env_t", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_env_t", loader))
loader.exec_module(SL)


class EnvNumbers(unittest.TestCase):
    def test_unset_and_empty_use_the_default(self):
        with mock.patch.dict(os.environ, {"X_EMPTY": "  "}):
            self.assertEqual(SL.env_int("X_EMPTY", 7), 7)
            self.assertEqual(SL.env_float("X_UNSET", 2.5), 2.5)

    def test_a_valid_value_wins(self):
        with mock.patch.dict(os.environ, {"X_N": "12", "X_F": "0.5"}):
            self.assertEqual((SL.env_int("X_N", 7), SL.env_float("X_F", 2)), (12, 0.5))

    def test_an_invalid_value_names_the_variable_and_uses_the_default(self):
        with mock.patch.dict(os.environ, {"X_BAD": "abc"}), mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(SL.env_int("X_BAD", 7), 7)
        self.assertIn("X_BAD='abc'", err.getvalue())

    def test_the_fallback_name_is_read_when_the_first_is_unset(self):
        with mock.patch.dict(os.environ, {"X_ALIAS": "5"}):
            self.assertEqual(SL.env_int("X_MAIN", 19, fallback="X_ALIAS"), 5)

    def test_import_survives_empty_and_garbage_stack_land_variables(self):
        env = {"STACK_LAND_MAX": "", "STACK_LAND_GIT_TIMEOUT": "x", "STACK_LAND_PRECHECK_NICE": ""}
        with mock.patch.dict(os.environ, env):
            ld = importlib.machinery.SourceFileLoader("stack_env_t2", PATH)
            mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_env_t2", ld))
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                ld.exec_module(mod)
        self.assertEqual((mod.STACK_MAX, mod.GIT_STEP_TIMEOUT, mod.PRECHECK_NICE), (8, 60.0, 19))
        self.assertIn("STACK_LAND_GIT_TIMEOUT", err.getvalue())

    def test_no_raw_int_or_float_env_read_is_left(self):
        text = Path(PATH).read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\b(?:int|float)\(os\.environ\.get\(", text))


if __name__ == "__main__":
    unittest.main()
