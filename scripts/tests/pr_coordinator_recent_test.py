"""pr-coordinator #85: recent-cancels.json is written merge-on-write, so the pass, the degraded tick and
--sweep-pr-events never drop each other's cancel timestamps."""
import importlib.machinery, importlib.util, json, tempfile, time, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_recent", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_recent", loader))
loader.exec_module(PC)


class SaveRecent(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        for patch in (mock.patch.object(PC, "STATE", self.state), mock.patch.dict(PC.RECENT, {}, clear=True)):
            patch.start()
            self.addCleanup(patch.stop)

    def disk(self):
        return json.loads((self.state / PC.RECENT_FILE).read_text(encoding="utf-8"))

    def test_another_writers_entries_survive_and_the_newest_timestamp_wins(self):
        now = time.time()
        (self.state / PC.RECENT_FILE).write_text(json.dumps({"1": now - 5, "2": now - 50}), encoding="utf-8")
        PC.RECENT.update({"2": now - 10, "3": now})   # this process saw 2 newer, never read 1
        PC.save_recent()
        got = self.disk()
        self.assertEqual(sorted(got), ["1", "2", "3"])
        self.assertEqual(got["2"], now - 10)

    def test_an_older_in_memory_timestamp_does_not_replace_a_newer_one_on_disk(self):
        now = time.time()
        (self.state / PC.RECENT_FILE).write_text(json.dumps({"1": now}), encoding="utf-8")
        PC.RECENT["1"] = now - 100
        PC.save_recent()
        self.assertEqual(self.disk()["1"], now)

    def test_expired_entries_are_dropped_and_a_missing_state_dir_is_created(self):
        PC.RECENT.update({"old": time.time() - 4000, "new": time.time()})
        with mock.patch.object(PC, "STATE", self.state / "nested"):
            PC.save_recent()
            text = (self.state / "nested" / PC.RECENT_FILE).read_text(encoding="utf-8")
            self.assertEqual(list(json.loads(text)), ["new"])


if __name__ == "__main__":
    unittest.main()
