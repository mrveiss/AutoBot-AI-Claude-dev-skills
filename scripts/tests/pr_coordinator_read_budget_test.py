"""pr-coordinator #133: the read phase has a wall-clock budget (no silent hang), prints progress, and the first-parent
commit walk persists its immutable facts so a later tick does not repeat it."""
import importlib.machinery, importlib.util, io, tempfile, time, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_budget", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_budget", loader))
loader.exec_module(PC)


def sha(i):
    return f"{i:040x}"


class ReadBudgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patches = [mock.patch.object(PC, "STATE", Path(self.tmp.name)),
                   mock.patch.dict(PC._FACTS, {"d": None, "dirty": False})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        PC.READ_DEADLINE[0] = None
        self.addCleanup(lambda: PC.READ_DEADLINE.__setitem__(0, None))

    def chain(self, depth):
        """head = sha(depth) -> ... -> sha(1): every commit a merge of main (second parent sha(1000+i))."""
        calls = []

        def fake_sh(*cmd, **kw):
            calls.append(cmd[2])
            tail = cmd[2].rsplit("/", 1)[1]
            if "/compare/" in cmd[2]:
                return "ahead"
            i = int(tail, 16)
            return f"{sha(i)}\t{sha(i - 1)},{sha(1000 + i)}\t0\tMerge main"
        return calls, fake_sh

    def test_walk_persists_commit_facts_and_second_walk_makes_no_calls(self):
        calls, fake = self.chain(5)
        with mock.patch.object(PC, "sh_rc", lambda *a, **k: (0, fake(*a), "")):
            self.assertTrue(PC._walk_carries(sha(1), sha(5)))
            first = len(calls)
            PC.facts_flush()
            self.assertTrue((Path(self.tmp.name) / PC.FACTS_FILE).exists())
            PC._FACTS.update(d=None, dirty=False)          # a new tick: memory gone, file stays
            PC.TICK.clear()
            self.assertTrue(PC._walk_carries(sha(1), sha(5)))
        self.assertGreater(first, 0)
        self.assertEqual(len(calls), first, "the second walk must read nothing from gh")

    def test_spent_budget_stops_gh_calls_with_BaseException(self):
        PC.READ_DEADLINE[0] = time.monotonic() - 1
        with mock.patch.object(PC, "run_unbounded") as run, mock.patch.object(PC, "run_bounded") as bounded:
            with self.assertRaises(PC.ReadBudgetSpent):
                PC.sh("gh", "api", "x")
        run.assert_not_called()
        bounded.assert_not_called()

    def test_prefetch_phase_is_bounded_and_prints_progress(self):
        prs = [{"number": n, "headRefOid": sha(n)} for n in range(1, 7)]

        def slow(p, *a):
            time.sleep(0.2)
            PC.check_read_budget()
            return None
        log = []
        buf = io.StringIO()
        with mock.patch.object(PC, "READ_BUDGET_SECS", 0), mock.patch.object(PC, "READ_WORKERS", 2), \
                mock.patch.object(PC, "main_sha"), mock.patch.object(PC, "share_required_contexts"), \
                mock.patch.object(PC, "LOW_QUOTA", False), \
                mock.patch.object(PC, "_would_gate", return_value=True) as would_gate, \
                mock.patch.object(PC, "_prefetch_pr", slow), redirect_stdout(buf):
            r = mock.Mock()
            r.hgetall.return_value = {}
            PC.prefetch_reads(prs, r, {}, set(), {}, log)
        # (p, r, rv, deps, open_now): no `seen`
        self.assertTrue(all(len(c.args) == 5 for c in would_gate.call_args_list))
        out = buf.getvalue()
        self.assertIn("read phase: 6 PRs", out)
        self.assertIn("read phase done", out)
        self.assertTrue(all(str(p.get("unreadable", "")).startswith("ReadBudgetSpent") for p in prs))
        self.assertTrue(any("6 PRs skipped" in l for l in log))
        self.assertIsNone(PC.READ_DEADLINE[0])


class PassBudgetTest(unittest.TestCase):
    """#135: the serial per-PR pass stops at its budget, degrades the PRs it did not reach and prints progress."""
    def run_pass(self, budget, n=30):
        prs = [{"number": i} for i in range(1, n + 1)]
        seen_pass = []

        def fake_pass(p, *a):
            seen_pass.append(p["number"])
            time.sleep(0.05)
        log, buf = [], io.StringIO()
        with mock.patch.object(PC, "PASS_BUDGET_SECS", budget), mock.patch.object(PC, "_pr_pass", fake_pass), \
                mock.patch.object(PC, "degrade_pr"), redirect_stdout(buf):
            PC.pr_pass_all(prs, None, None, ({}, set()), {}, log, [], [])
        return prs, seen_pass, log, buf.getvalue()

    def test_spent_budget_skips_remaining_prs_and_says_so(self):
        prs, ran, log, out = self.run_pass(0.2)
        self.assertLess(len(ran), 30)
        self.assertGreater(len(ran), 0)
        skipped = [p for p in prs if str(p.get("unreadable", "")).startswith("PassBudgetSpent")]
        self.assertEqual(len(ran) + len(skipped), 30)
        self.assertIn("pr pass done", out)
        self.assertTrue(any(l.startswith("ATTENTION pr pass done") for l in log))

    def test_within_budget_runs_all_and_prints_progress(self):
        prs, ran, log, out = self.run_pass(60)
        self.assertEqual(len(ran), 30)
        self.assertIn("pr pass: 25/30", out)
        self.assertFalse(log)


class LandingBudgetTest(unittest.TestCase):
    """#137: behind-ok is a read (a rehearsal may run it) and the landing pass stops at its budget."""
    def test_behind_ok_is_a_read_script(self):
        self.assertTrue(PC.is_read(["/x/scripts/behind-ok", "5"]))
        self.assertFalse(PC.is_read(["/x/scripts/safe-merge", "5"]))

    def test_landing_pass_stops_at_budget_and_prints_progress(self):
        slots = list(range(1, 31))
        pmap = {n: {} for n in slots}
        ran, log, buf = [], [], io.StringIO()

        def fake(n, *a):
            ran.append(n)
            time.sleep(0.05)
        with mock.patch.object(PC, "LAND_BUDGET_SECS", 0.2), mock.patch.object(PC, "_land_guarded", fake), \
                mock.patch.object(PC, "landing_plan", lambda *a: [(n, []) for n in slots]), redirect_stdout(buf):
            PC.landing_pass(slots, [], pmap, {}, (), None, {}, log, [])
        self.assertTrue(0 < len(ran) < 30)
        self.assertIn("landing pass done", buf.getvalue())
        self.assertTrue(any("landing pass budget" in l for l in log))


if __name__ == "__main__":
    unittest.main()
