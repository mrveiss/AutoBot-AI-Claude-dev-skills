"""scripts/precommit/check-added-lines.py (#98): shebang detection reads one line; the 30-line rule is a ratchet."""
import importlib.util, tempfile, unittest
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "precommit" / "check-added-lines.py"
spec = importlib.util.spec_from_file_location("check_added_lines", PATH)
CAL = importlib.util.module_from_spec(spec)
spec.loader.exec_module(CAL)


def fn(name, body_lines):
    return f"def {name}():\n" + "".join(f"    x{i} = {i}\n" for i in range(body_lines))


class IsPython(unittest.TestCase):
    def check(self, text):
        f = Path(tempfile.mkdtemp()) / "tool"
        f.write_text(text, encoding="utf-8")
        return CAL.is_python(str(f))

    def test_python_shebang_on_the_first_line(self):
        self.assertTrue(self.check("#!/usr/bin/env python3\nprint(1)\n"))

    def test_python_word_on_the_second_line_is_not_enough(self):
        self.assertFalse(self.check("#!/bin/bash\n# python is mentioned here\n"))

    def test_py_suffix(self):
        self.assertTrue(CAL.is_python("anything.py"))


class Ratchet(unittest.TestCase):
    def long(self, name, extra, baseline):
        src = fn(name, 30 + extra)
        return CAL.long_functions("scripts/x", set(range(1, 100)), baseline, src)

    def test_new_over_length_function_fails(self):
        self.assertEqual(len(self.long("f", 5, {})), 1)

    def test_baselined_function_may_stay_but_not_grow(self):
        size = 31 + 5                                  # def line + 35 body lines
        self.assertEqual(self.long("f", 5, {"scripts/x": {"f": size}}), [])
        self.assertEqual(len(self.long("f", 6, {"scripts/x": {"f": size}})), 1)

    def test_untouched_over_length_function_is_not_reported(self):
        self.assertEqual(CAL.long_functions("scripts/x", {999}, {}, fn("f", 40)), [])

    def test_short_function_passes(self):
        self.assertEqual(self.long("f", -5, {}), [])

    def test_committed_baseline_covers_the_known_long_functions(self):
        base = CAL.load_baseline()
        self.assertIn("main", base["scripts/pr-coordinator"])
        self.assertTrue(all(isinstance(v, int) for fns in base.values() for v in fns.values()))


class BaselineRatchet(unittest.TestCase):
    OLD = '{"scripts/x": {"f": 40, "g": 35}}'

    def test_lowering_or_deleting_an_entry_is_fine(self):
        self.assertEqual(CAL.baseline_problems('{"scripts/x": {"f": 39}}', self.OLD), [])

    def test_unchanged_baseline_is_fine(self):
        self.assertEqual(CAL.baseline_problems(self.OLD, self.OLD), [])

    def test_raising_a_value_is_refused(self):
        bad = CAL.baseline_problems('{"scripts/x": {"f": 41, "g": 35}}', self.OLD)
        self.assertEqual(len(bad), 1)
        self.assertIn("scripts/x::f raised to 41", bad[0])

    def test_a_new_entry_is_refused(self):
        self.assertIn("is new", CAL.baseline_problems('{"scripts/x": {"f": 40, "h": 31}}', self.OLD)[0])
        self.assertIn("is new", CAL.baseline_problems('{"scripts/y": {"f": 1}, "scripts/x": {"f": 40}}', self.OLD)[0])

    def test_a_brand_new_baseline_file_has_nothing_to_compare(self):
        self.assertEqual(CAL.baseline_problems(self.OLD, None), [])

    def test_garbage_is_refused(self):
        self.assertEqual(len(CAL.baseline_problems("{", self.OLD)), 1)

    def test_committed_pr_coordinator_main_stays_at_the_release_value(self):
        self.assertEqual(CAL.load_baseline()["scripts/pr-coordinator"]["main"], 139)


class IndexBaseline(unittest.TestCase):
    """An unstaged working-tree raise of the baseline must not loosen the ratchet: the index is what is read."""
    def test_unstaged_baseline_raise_is_ignored(self):
        import os, subprocess
        rel = CAL.BASELINE_REL
        with tempfile.TemporaryDirectory() as d:
            run = lambda *a: subprocess.run(["git", "-C", d, *a], check=True, capture_output=True)
            run("init", "-q")
            os.makedirs(os.path.join(d, "scripts/precommit"))
            f = os.path.join(d, rel)
            Path(f).write_text('{"scripts/x": {"f": 40}}', encoding="utf-8")
            run("add", rel)
            Path(f).write_text('{"scripts/x": {"f": 400}}', encoding="utf-8")      # unstaged raise
            cwd = os.getcwd()
            os.chdir(d)
            try:
                self.assertEqual(CAL.load_baseline(), {"scripts/x": {"f": 40}})
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
