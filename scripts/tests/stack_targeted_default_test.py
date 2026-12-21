"""#264: --build runs the targeted pre-check by default; `--no-precheck-targeted REASON` opts out loudly, recorded."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_tgt_t", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_tgt_t", loader))
loader.exec_module(SL)


class TargetedDefault(unittest.TestCase):
    def parse(self, *argv):
        return SL.build_parser().parse_args(["--build", *argv, "1"])

    def setUp(self):
        self.addCleanup(SL.TARGETED_SKIP.__setitem__, 0, "")
        SL.TARGETED_SKIP[0] = ""

    def test_a_plain_build_runs_the_targeted_pre_check(self):
        self.assertTrue(SL.targeted_wanted(self.parse()))
        self.assertEqual(SL.TARGETED_SKIP[0], "")

    def test_the_old_flag_is_an_accepted_no_op(self):
        self.assertTrue(SL.targeted_wanted(self.parse("--precheck-targeted")))

    def test_the_opt_out_is_loud_and_keeps_the_reason(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertFalse(SL.targeted_wanted(self.parse("--no-precheck-targeted", "host down")))
        self.assertIn("TARGETED PRE-CHECK SKIPPED", err.getvalue())
        self.assertEqual(SL.TARGETED_SKIP[0], "host down")

    def test_the_opt_out_without_a_reason_is_refused(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            SL.targeted_wanted(self.parse("--no-precheck-targeted", "  "))

    def test_the_skip_reason_is_recorded_in_the_stack_state(self):
        steps = [{"merge_sha": "m", "tree": "t", "pr": 1}]
        with mock.patch.object(SL, "stack_ours", return_value=False), mock.patch.object(SL, "untested_since",
                                                                                         return_value=""):
            SL.TARGETED_SKIP[0] = "host down"
            st = SL.new_stack_state(steps, ("b", "bt", "db"), None, (False, False))
            self.assertEqual(st["targeted_skipped"], "host down")
            SL.TARGETED_SKIP[0] = ""
            self.assertNotIn("targeted_skipped", SL.new_stack_state(steps, ("b", "bt", "db"), None, (False, True)))

    def test_the_opt_out_needs_build(self):
        ap = SL.build_parser()
        with mock.patch.object(SL, "try_lock", return_value=None), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                SL.dispatch(ap, ap.parse_args(["--plan", "--no-precheck-targeted", "why", "1"]))

    def test_the_flag_and_its_opt_out_together_are_refused(self):
        ap = SL.build_parser()
        err = io.StringIO()
        with mock.patch.object(SL, "try_lock", return_value=None), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit):
                SL.dispatch(ap, ap.parse_args(["--build", "--precheck-targeted", "--no-precheck-targeted", "why", "1"]))
        self.assertIn("contradict", err.getvalue())

    def test_the_help_names_the_default_and_the_hosts_variable(self):
        text = SL.build_parser().format_help() + Path(PATH).read_text(encoding="utf-8").split('"""')[1]
        self.assertIn("SIDE_TEST_HOSTS", text)
        self.assertIn("DEFAULT of --build", text)


if __name__ == "__main__":
    unittest.main()
