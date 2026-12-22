"""#319: a GREEN stack whose every unlanded member's head moved by the PR's own commits can never pass the head-moved
gate, so it is not in flight and the next build of those members supersedes it. A member still at its recorded head,
a bot-only main sync, or an unreadable history keeps the stack in flight (it may still land). Pure: network stubbed."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import datetime, importlib.machinery, importlib.util, io, json, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_green_moved", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_green_moved", loader))
loader.exec_module(SL)

OLD, NEW = "0" * 40, "1" * 40
GREEN = ("completed", "success", "t" * 40, "")
REASON = "superseded by stack 20261222-1300: every unlanded member's head moved"


def stack(sid="20261222-1150", heads=None):
    heads = heads or {23538: OLD}
    return {"id": sid, "branch": f"stack/{sid}", "tip": "t" * 40, "run_id": 5, "landed": [],
            "created": datetime.datetime.now().isoformat(), "prs": [{"pr": n, "head": h} for n, h in heads.items()]}


class GreenMoved(unittest.TestCase):
    def setUp(self):
        SL.DRAINED.clear()
        SL._MOVED_MEMO.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.live, self.own = {23538: NEW, 23540: OLD}, {23538: True}
        for p in (mock.patch.object(SL, "STATE", Path(self.tmp.name)),
                  mock.patch.object(SL, "run_info", return_value=GREEN),
                  mock.patch.object(SL, "pr_merged", return_value=False),
                  mock.patch.object(SL, "pr_facts", side_effect=lambda n: {"headRefOid": self.live[n]}),
                  mock.patch.object(SL, "own_commits_since", side_effect=lambda n, o, h: self.own.get(n, False))):
            p.start()
            self.addCleanup(p.stop)

    def supersede(self, old):
        (Path(self.tmp.name) / f"{old['id']}.json").write_text(json.dumps(old), encoding="utf-8")
        with mock.patch.object(SL, "retire_stack", return_value=[]) as retire:
            self.assertEqual(SL.supersede_older(stack("20261222-1300")), [])
        return retire

    def test_a_moved_one_member_green_stack_is_not_in_flight_and_is_superseded_with_the_reason(self):
        old = stack()
        self.assertFalse(SL.stack_in_flight(old))                  # the next build of #23538 is not DEFERRED
        retire = self.supersede(old)
        retire.assert_called_once()
        self.assertEqual(retire.call_args.args[2], REASON)

    def test_a_member_still_at_its_recorded_head_keeps_the_green_stack_in_flight(self):
        old = stack(heads={23538: OLD, 23540: OLD})                # #23540 unmoved: it may still land
        self.assertTrue(SL.stack_in_flight(old))
        self.supersede(old).assert_not_called()

    def test_a_bot_only_main_sync_does_not_count_as_moved(self):
        self.own[23538] = False                                    # only a merge of origin/main into the PR
        self.assertTrue(SL.stack_in_flight(stack()))
        self.supersede(stack()).assert_not_called()

    def test_an_unreadable_history_keeps_the_stack_fail_closed(self):
        self.own[23538] = None
        self.assertTrue(SL.stack_in_flight(stack()))
        self.supersede(stack()).assert_not_called()

    def test_a_head_unchanged_needs_no_history_read(self):
        self.live[23538] = OLD
        with mock.patch.object(SL, "own_commits_since") as own:
            self.assertTrue(SL.stack_in_flight(stack()))
        own.assert_not_called()

    def test_a_gh_error_reading_the_head_keeps_the_stack_in_flight_and_aborts_nothing(self):
        with mock.patch.object(SL, "pr_facts", side_effect=SystemExit(76)), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertTrue(SL.stack_in_flight(stack()))           # no SystemExit escapes the planning pass
            self.supersede(stack()).assert_not_called()
        self.assertIn("head unreadable", err.getvalue())

    def test_the_history_read_is_memoised_for_the_whole_invocation(self):
        with mock.patch.object(SL, "own_commits_since", return_value=True) as own:
            for _ in range(3):
                self.assertFalse(SL.stack_in_flight(stack()))
        own.assert_called_once()

    def test_a_red_stack_is_still_superseded_as_before(self):
        with mock.patch.object(SL, "run_info", return_value=("completed", "failure", "", "")), \
                mock.patch.object(SL, "partial_pending", return_value=False):
            retire = self.supersede(stack())
        self.assertEqual(retire.call_args.args[2], "superseded by stack 20261222-1300")


    def test_a_non_stack_json_in_the_state_dir_is_never_read_as_a_stack(self):
        state = Path(self.tmp.name)
        (state / "precheck-red.json").write_text(json.dumps({"abc:def": {"pr": 1}}), encoding="utf-8")
        for sid in ("20261222-1150", "20261222-115007", "20261222-1150-p2"):
            (state / f"{sid}.json").write_text(json.dumps(stack(sid)), encoding="utf-8")
        self.assertEqual([f.name for f in SL.stack_state_files()],      # sorted by file name, precheck-red excluded
                         sorted(f"{sid}.json" for sid in ("20261222-1150", "20261222-115007", "20261222-1150-p2")))
        self.assertEqual(SL.PRECHECK_RED_FILE.name in SL.NON_STACK_JSON, True)
        with mock.patch.object(SL, "retire_stack", return_value=[]):
            warn = SL.supersede_older(stack("20261222-1300"))
        self.assertFalse([w for w in warn if "precheck-red" in w])     # was: "precheck-red: not superseded: 'id'"
        self.assertEqual([s["id"] for s in SL.stack_states() if s["id"] == "precheck-red"], [])

if __name__ == "__main__":
    unittest.main()
