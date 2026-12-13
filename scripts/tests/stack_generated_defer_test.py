"""stack-land --plan: a hand-written conflict still stops it (generated-only conflicts: stack_regen_test); the default
stack size is 8. No gh, no git: merge_chain faked."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


SL = load("sl_gendefer", "stack-land")
API = "autobot-frontend/src/types/generated/api.ts"
PRS = [(1, "a"), (2, "b"), (3, "c")]


def fake_chain(conflicting, files):
    """merge_chain stand-in: member `conflicting` hits a hand-written conflict whenever an earlier member is present."""
    def chain(base, prs, conflict_files=None, regen=False):
        ns = [n for n, _ in prs]
        if conflicting in ns and ns.index(conflicting) > 0:
            if conflict_files is not None:
                conflict_files.extend(files)
            return [{"pr": n} for n in ns[:ns.index(conflicting)]], (conflicting, "CONFLICT")
        return [{"pr": n} for n in ns], None
    return chain


class PlanStops(unittest.TestCase):
    """#180: a generated-only conflict is no longer deferred (see stack_regen_test); a hand-written one still stops."""
    def test_hand_written_conflict_still_stops_and_truncates(self):
        with mock.patch.object(SL, "merge_chain", side_effect=fake_chain(2, [API, "autobot-backend/x.py"])):
            kept, conflict = SL.plan_chain("base", PRS)
        self.assertEqual([n for n, _ in kept], [1])
        self.assertEqual(conflict[0], 2)

    def test_no_deferral_left(self):
        self.assertFalse(hasattr(SL, "defer_line") or hasattr(SL, "generated_sharer"))

    def test_constant_names_the_three_generated_files(self):
        self.assertEqual(set(SL.GENERATED_FILES), {API, "autobot-slm-frontend/src/types/generated/api.ts",
                                                   "openapi.json"})


class DefaultMax(unittest.TestCase):
    def test_default_stack_size_is_eight(self):
        self.assertEqual(SL.STACK_MAX, 8)
        self.assertEqual(SL.build_parser().parse_args(["--plan", "1"]).max, 8)


if __name__ == "__main__":
    unittest.main()
