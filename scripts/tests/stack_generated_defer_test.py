"""stack-land --plan/--build: a conflict confined to regenerated shared files defers the later member and the plan
goes on; a hand-written conflict still stops it; the default stack size is 8. No gh, no git: merge_chain/git faked."""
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
    """merge_chain stand-in: member `conflicting` conflicts on `files` whenever an earlier member is present."""
    def chain(base, prs, conflict_files=None):
        ns = [n for n, _ in prs]
        if conflicting in ns and ns.index(conflicting) > 0:
            if conflict_files is not None:
                conflict_files.extend(files)
            return [{"pr": n} for n in ns[:ns.index(conflicting)]], (conflicting, "CONFLICT")
        return [{"pr": n} for n in ns], None
    return chain


def fake_git(touched):
    def git(*a, **k):
        head = a[-1].split("...")[1]
        return 0, "\n".join(touched.get(head, [])), ""
    return git


class Deferral(unittest.TestCase):
    def run_plan(self, files, touched):
        with mock.patch.object(SL, "merge_chain", side_effect=fake_chain(2, files)), \
                mock.patch.object(SL, "git", side_effect=fake_git(touched)), mock.patch("builtins.print") as pr:
            kept, conflict = SL.plan_chain("base", PRS)
        return kept, conflict, [str(c.args[0]) for c in pr.call_args_list]

    def test_generated_only_conflict_defers_later_and_keeps_the_rest(self):
        kept, conflict, out = self.run_plan([API], {"a": [API], "b": [API]})
        self.assertEqual([n for n, _ in kept], [1, 3])
        self.assertIsNone(conflict)
        self.assertEqual(out, [f"DEFERRED #2: shares generated {API} with #1; next stack after regen"])

    def test_hand_written_conflict_still_stops_and_truncates(self):
        kept, conflict, out = self.run_plan([API, "autobot-backend/x.py"], {"a": [API, "autobot-backend/x.py"]})
        self.assertEqual([n for n, _ in kept], [1])
        self.assertEqual(conflict[0], 2)
        self.assertEqual(out, [])

    def test_generated_conflict_without_an_earlier_owner_is_not_deferred(self):
        kept, conflict, _ = self.run_plan([API], {"a": ["other.py"], "b": [API]})
        self.assertEqual(conflict[0], 2)

    def test_build_defers_instead_of_dropping(self):
        with mock.patch.object(SL, "merge_chain", side_effect=fake_chain(2, ["openapi.json"])), \
                mock.patch.object(SL, "git", side_effect=fake_git({"a": ["openapi.json"]})), \
                mock.patch("builtins.print") as pr:
            steps, prs = SL.merge_dropping_conflicts("base", PRS)
        self.assertEqual([n for n, _ in prs], [1, 3])
        lines = [str(c.args[0]) for c in pr.call_args_list]
        self.assertEqual(lines, ["DEFERRED #2: shares generated openapi.json with #1; next stack after regen"])

    def test_constant_names_the_three_generated_files(self):
        self.assertEqual(set(SL.GENERATED_FILES), {API, "autobot-slm-frontend/src/types/generated/api.ts",
                                                   "openapi.json"})


class DefaultMax(unittest.TestCase):
    def test_default_stack_size_is_eight(self):
        self.assertEqual(SL.STACK_MAX, 8)
        self.assertEqual(SL.build_parser().parse_args(["--plan", "1"]).max, 8)


if __name__ == "__main__":
    unittest.main()


class PhaseGate(unittest.TestCase):
    """A member with a persisted landing sync merges only once `carried` (#180; the sync itself is #181)."""
    S = {"pr": 4, "head": "f" * 40}

    def test_no_phase_goes(self):
        self.assertEqual(SL.phase_refusal(self.S), "")

    def test_carried_goes(self):
        self.assertEqual(SL.phase_refusal({**self.S, "phase": "carried"}), "")

    def test_pushed_and_head_seen_refuse_before_the_merge(self):
        for phase in ("pushed", "head-seen"):
            self.assertIn("refused by gate regen-carry", SL.phase_refusal({**self.S, "phase": phase}))

    def test_land_one_never_merges_an_uncarried_member(self):
        st = {"base": "m", "landed": []}
        with mock.patch.object(SL, "live_main", return_value="m"), mock.patch.object(SL, "pc") as pc:
            why = SL.land_one(st, {**self.S, "phase": "pushed"})
        self.assertIn("regen-carry", why)
        pc.return_value.sh_rc.assert_not_called()

    def test_generated_files_have_one_home(self):
        ns = load("sr_home", "stack_regen.py")
        self.assertEqual(SL.GENERATED_FILES, ns.GENERATED_FILES)
