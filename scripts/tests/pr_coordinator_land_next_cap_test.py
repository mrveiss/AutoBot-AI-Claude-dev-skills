"""`land-next` = the first STACK_MAX admissible OPEN PRs in order.json order (dev-skills #131, owner 2026-12-09); slot
holding plays no part; the label is removed from every other PR, paced per tick. preflight-dispatch refuses an
unlabelled PR."""
import importlib.machinery, importlib.util, os, stat, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("pr_coordinator_lncap", str(HERE / "pr-coordinator"))
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_lncap", loader))
loader.exec_module(PC)


def pr(n, labeled=False, **kw):
    return {"number": n, "labels": {"nodes": [{"name": "land-next"}] if labeled else []}, "mergeable": "MERGEABLE",
            "isCrossRepository": False, **kw}


class SetRules(unittest.TestCase):
    def test_follows_order_json_and_ignores_slots(self):
        prs = [pr(n) for n in range(1, 21)]
        self.assertEqual(PC.next_stack_set(prs, [15, 3, 9, 1]), [15, 3, 9, 1])

    def test_capped_at_stack_max(self):
        prs = [pr(n) for n in range(1, 31)]
        self.assertEqual(PC.next_stack_set(prs, list(range(30, 0, -1))), list(range(30, 30 - PC.STACK_MAX, -1)))

    def test_skips_conflicting_fork_held_closed_unpark_failed(self):
        prs = [pr(1, mergeable="CONFLICTING"), pr(2, isCrossRepository=True), pr(3), pr(4), pr(6), pr(7)]
        got = PC.next_stack_set(prs, [1, 2, 3, 4, 5, 6, 7], unpark_failed={6}, held={3})   # 5 is closed (not in prs)
        self.assertEqual(got, [4, 7])

    def test_running_stack_members_are_kept_first(self):
        prs = [pr(n) for n in range(1, 21)]
        got = PC.next_stack_set(prs, list(range(1, 21)), stack_members=[18, 19])
        self.assertEqual(got[:2], [18, 19])
        self.assertEqual(len(got), PC.STACK_MAX)

    def test_unlisted_pr_is_not_admitted(self):
        self.assertEqual(PC.next_stack_set([pr(1), pr(2)], [2]), [2])


class Sync(unittest.TestCase):
    def setUp(self):
        PC.TICK.clear()
        self.edits = []
        for k, v in dict(DRY=False, sh=lambda *a, **k: self.edits.append((a[3], a[6])) or "").items():
            m = mock.patch.object(PC, k, v)
            m.start()
            self.addCleanup(m.stop)
        self.addCleanup(PC.TICK.clear)

    def test_91_labeled_become_stack_max_in_order(self):
        prs = [pr(n, True) for n in range(1, 92)]
        order = [50, 40, 30, 60, 70, 80, 90, 91, 2]
        with mock.patch.object(PC, "LABEL_EDITS_PER_TICK", 1000):
            PC.sync_land_next_labels(prs, order, set(), [])
        removed = {int(e[0]) for e in self.edits if e[1] == "--remove-label"}
        self.assertEqual(set(range(1, 92)) - removed, {50, 40, 30, 60, 70, 80, 90, 91})
        self.assertEqual(len(removed), 83)

    def test_adds_next_in_order_without_slot_and_skips_unpark_failed(self):
        prs = [pr(1), pr(2), pr(3, True)]
        PC.sync_land_next_labels(prs, [1, 2, 3], {1}, [])
        self.assertIn(("--add-label", "2"), [(e[1], e[0]) for e in self.edits])
        self.assertNotIn(("--add-label", "1"), [(e[1], e[0]) for e in self.edits])

    def test_removals_are_paced_per_tick(self):
        prs = [pr(n, True) for n in range(1, 61)]
        with mock.patch.object(PC, "LABEL_EDITS_PER_TICK", 20):
            PC.sync_land_next_labels(prs, [], set(), [])
        self.assertEqual(len(self.edits), 20)
        PC.TICK.clear()
        with mock.patch.object(PC, "LABEL_EDITS_PER_TICK", 20):
            PC.sync_land_next_labels(prs, [], set(), [])
        self.assertEqual(len(self.edits), 40)


class Helper(unittest.TestCase):
    def run_helper(self, labels):
        with tempfile.TemporaryDirectory() as d:
            gh = Path(d) / "gh"
            gh.write_text('#!/bin/sh\ncase "$*" in *"pr view"*) printf "abc\\tbr\\tfalse\\t%s\\n" "$FAKE_LABELS";; '
                          '*) echo CALLED_API >&2; exit 1;; esac\n', encoding="utf-8")
            gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "REPO": "o/r", "FAKE_LABELS": labels}
            return subprocess.run([str(HERE / "preflight-dispatch"), "7"], env=env, capture_output=True, text=True)

    def test_refuses_unlabelled_pr(self):
        r = self.run_helper("bug,ci")
        self.assertEqual(r.returncode, 2)
        self.assertIn("lacks land-next", r.stderr)
        self.assertNotIn("CALLED_API", r.stderr)

    def test_labelled_pr_proceeds_past_the_gate(self):
        r = self.run_helper("bug,land-next")
        self.assertNotIn("lacks land-next", r.stderr)


if __name__ == "__main__":
    unittest.main()
