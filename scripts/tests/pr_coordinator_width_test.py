"""CI slot width of scripts/pr-coordinator: PR_COORDINATOR_WIDTH validation, one-slot admission (owner 2026-12-05)."""
import importlib.machinery, importlib.util, sys, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_width", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_width", loader))
loader.exec_module(PC)


def load_fresh():
    ld = importlib.machinery.SourceFileLoader("pr_coordinator_width_fresh", PATH)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_width_fresh", ld))
    ld.exec_module(mod)
    return mod


class Width(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(PC, "PREFLIGHT", False)   # legacy slot pool (WIDTH): pre-flight is the default now
        patch.start()
        self.addCleanup(patch.stop)

    def test_default_is_four(self):
        """Owner 2026-12-06: up to 4 READY PRs run CI early; landing stays strictly in order (pr-coordinator WIDTH)."""
        self.assertEqual(PC.WIDTH, 4)

    def test_valid_values(self):
        self.assertEqual(PC.slot_width("1"), 1)
        self.assertEqual(PC.slot_width("3"), 3)

    def test_invalid_values_rejected(self):
        for bad in ("0", "-1", "", "two", "1.5", None):
            with self.assertRaises(SystemExit, msg=repr(bad)):
                PC.slot_width(bad)

    def test_one_held_slot_admits_nothing(self):
        with mock.patch.object(PC, "WIDTH", 1):
            self.assertEqual(PC.admit_fifo([10], [11, 12]), [10])

    def test_freed_slot_admits_next_eligible(self):
        with mock.patch.object(PC, "WIDTH", 1):
            self.assertEqual(PC.admit_fifo([], [11, 12]), [11])

    def test_width_two_still_fills_two(self):
        self.assertEqual(PC.admit_fifo([], [11, 12, 13], 2), [11, 12])


class LandingOrder(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(PC, "PREFLIGHT", False)   # legacy slot pool (WIDTH): pre-flight is the default now
        patch.start()
        self.addCleanup(patch.stop)

    def test_listed_first_and_unlisted_held_back(self):
        self.assertEqual(PC.apply_order([22375, 22400, 22380], [22380, 22400]), [22380, 22400])
        with mock.patch.object(PC, "WIDTH", 1):
            self.assertEqual(PC.admit_fifo([], PC.apply_order([22375, 22400, 22380], [22400, 22380])), [22400])

    def test_absent_or_empty_is_arrival_fifo(self):
        self.assertEqual(PC.apply_order([22375, 22380, 22400], []), [22375, 22380, 22400])
        with mock.patch.object(PC, "WIDTH", 1):
            self.assertEqual(PC.admit_fifo([], PC.apply_order([22375, 22400], [])), [22375])

    def test_unlisted_pin_dependency_of_listed_pr_is_admitted(self):
        deps = {"22400": [22375]}
        self.assertEqual(PC.apply_order([22375, 22376], [22400], [22400], deps, [22375, 22376, 22400]), [22375])

    def test_transitive_unlisted_dependency_goes_before_first_dependent(self):
        deps = {"4": [3], "3": [2]}
        self.assertEqual(PC.apply_order([2, 3, 9], [4], [4], deps, [2, 3, 4, 9]), [2, 3])

    def test_unrelated_unlisted_still_blocked_while_listed_pin_waits(self):
        self.assertEqual(PC.apply_order([22375], [22400], waiting=[22400]), [])

    def test_unblocker_lane_ahead_of_order_and_never_dropped(self):
        self.assertEqual(PC.apply_order([5, 6, 7], [6], unblock=[7]), [7, 6])

    def test_land_order_follows_order_json_then_number(self):
        self.assertEqual(PC.land_order([3, 1, 2], [3]), [3, 1, 2])
        self.assertEqual(PC.land_order([3, 1, 2]), [1, 2, 3])

    def test_order_phase_invalid_json_admits_nothing_and_pages(self):
        import tempfile
        d = Path(tempfile.mkdtemp())
        (d / "order.json").write_text("[1,", encoding="utf-8")
        log, att, seen = [], [], {}
        out = PC.order_phase([{"number": 1, "why": ""}], [1], d / "order.json", {}, set(), log, att, seen)
        self.assertEqual(out, ([], []))
        self.assertEqual(att[0]["kind"], "order-invalid")
        PC.order_phase([{"number": 1, "why": ""}], [1], d / "order.json", {}, set(), log, att, seen)
        self.assertEqual(len(att), 1)

    def test_pinned_pr_never_jumps_its_pin(self):
        # 22400 is pinned to 22380 (not eligible while 22380 is open): only 22380 is offered, never 22400 first
        self.assertEqual(PC.apply_order([22380], [22400, 22380], waiting=[22400]), [22380])

    def test_unlisted_resume_once_no_listed_pr_is_open(self):
        self.assertEqual(PC.apply_order([22375, 22376], [22380]), [22375, 22376])

    def test_held_back_reason_names_the_order(self):
        why = PC.order_held_back([22375, 22380], [22380], [22380])
        self.assertEqual(why, {22375: "waits for landing order: not in order.json (ahead: #22380)"})

    def test_load_order(self):
        import json, tempfile
        d = Path(tempfile.mkdtemp())
        self.assertEqual(PC.load_order(d / "order.json"), [])
        (d / "order.json").write_text(json.dumps([3, 1]), encoding="utf-8")
        self.assertEqual(PC.load_order(d / "order.json"), [3, 1])
        (d / "order.json").write_text('{"a": 1}', encoding="utf-8")
        with self.assertRaises(ValueError):
            PC.load_order(d / "order.json")


if __name__ == "__main__":
    unittest.main()


class PreflightMode(unittest.TestCase):
    """Owner 2026-12-08 (stack-only full suite): pre-flight slot width is separate from the stack size; the tier input
    is passed only when ci.yml declares it; default behaviour is unchanged."""
    CI_WITH = "on:\n  workflow_dispatch:\n    inputs:\n      tier:\n        required: false\n"
    CI_WITHOUT = "on:\n  workflow_dispatch:\n    inputs:\n      head_sha:\n        required: true\n"

    def setUp(self):
        PC._TIER_DECLARED.clear()

    def test_defaults_on_and_preflight_uncapped(self):
        self.assertTrue(PC.PREFLIGHT)
        self.assertEqual(PC.PREFLIGHT_WIDTH, sys.maxsize)

    def test_env_zero_turns_preflight_off(self):
        with mock.patch.dict("os.environ", {"PR_COORDINATOR_PREFLIGHT": "0"}):
            self.assertFalse(load_fresh().PREFLIGHT)

    def test_preflight_off_slot_cap_is_width(self):
        with mock.patch.object(PC, "PREFLIGHT", False):
            self.assertEqual(PC.slot_cap(), PC.WIDTH)

    def test_preflight_mode_widens_the_pool_and_admission(self):
        with mock.patch.object(PC, "PREFLIGHT", True), mock.patch.object(PC, "PREFLIGHT_WIDTH", 3), \
                mock.patch.object(PC, "sh_rc", return_value=(0, self.CI_WITH, "")):
            self.assertEqual(PC.slot_cap(), 3)
            self.assertEqual(PC.admit_fifo([], [1, 2, 3, 4, 5]), [1, 2, 3])

    def test_pool_stays_at_width_when_ci_yml_declares_no_tier_input(self):
        with mock.patch.object(PC, "PREFLIGHT", True), mock.patch.object(PC, "PREFLIGHT_WIDTH", 8), \
                mock.patch.object(PC, "sh_rc", return_value=(0, self.CI_WITHOUT, "")):
            self.assertEqual(PC.slot_cap(), PC.WIDTH)
            self.assertEqual(PC.admit_fifo([], list(range(1, 12))), [1, 2, 3, 4])

    def test_unreadable_ci_yml_keeps_the_current_width(self):
        with mock.patch.object(PC, "PREFLIGHT", True), mock.patch.object(PC, "sh_rc", return_value=(1, "", "x")):
            self.assertEqual(PC.slot_cap(), PC.WIDTH)

    def test_a_failed_or_empty_read_is_never_cached(self):
        for first in ((1, "", "x"), (0, "", ""), (0, "  \n", "")):
            PC._TIER_DECLARED.clear()
            with mock.patch.object(PC, "sh_rc", return_value=first):
                self.assertFalse(PC.tier_declared("br"))
            self.assertNotIn("br", PC._TIER_DECLARED)
            with mock.patch.object(PC, "sh_rc", return_value=(0, self.CI_WITH, "")):
                self.assertTrue(PC.tier_declared("br"))      # the next ask re-reads and now sees the input

    def test_preflight_marker_is_pruned_when_old_and_kept_when_fresh(self):
        now = 10_000_000
        old, new = now - PC.SEEN_MAX_AGE_SECS - 5, now - 10
        seen = {f"7:preflight:{'a' * 40}": old, f"8:preflight:{'b' * 40}": new, "7:red:x": old}
        PC.prune_seen(seen, now)
        self.assertEqual(sorted(seen), sorted([f"8:preflight:{'b' * 40}", "7:red:x"]))

    def test_a_good_read_is_cached_per_ref(self):
        with mock.patch.object(PC, "sh_rc", return_value=(0, self.CI_WITH, "")) as m:
            PC.tier_declared("a"), PC.tier_declared("a"), PC.tier_declared("b")
        self.assertEqual(m.call_count, 2)

    def test_tier_arg_only_when_declared(self):
        log = []
        with mock.patch.object(PC, "PREFLIGHT", True):
            with mock.patch.object(PC, "sh_rc", return_value=(0, self.CI_WITH, "")):
                self.assertEqual(PC.tier_args("ci.yml", "br", log), ["-f", "inputs[tier]=preflight"])
            PC._TIER_DECLARED.clear()
            with mock.patch.object(PC, "sh_rc", return_value=(0, self.CI_WITHOUT, "")):
                self.assertEqual(PC.tier_args("ci.yml", "br", log), [])
        self.assertIn("full suite", log[0])

    def test_no_tier_arg_when_off_or_other_workflow(self):
        with mock.patch.object(PC, "sh_rc", side_effect=AssertionError("must not read ci.yml")):
            with mock.patch.object(PC, "PREFLIGHT", False):
                self.assertEqual(PC.tier_args("ci.yml", "br", []), [])
            with mock.patch.object(PC, "PREFLIGHT", True):
                self.assertEqual(PC.tier_args("no-commit-trailers.yml", "br", []), [])
