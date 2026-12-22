"""pr-coordinator #117: a persisted gh fact is stored only after rc == 0 and a shape check (gh_fact). A failed call
prints its error JSON on stdout: it must store nothing, and the next tick must read again."""
import importlib.machinery, importlib.util, json, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "pr-coordinator")
loader = importlib.machinery.SourceFileLoader("pr_coordinator_fact_guard", PATH)
PC = importlib.util.module_from_spec(importlib.util.spec_from_loader("pr_coordinator_fact_guard", loader))
loader.exec_module(PC)

ERR = '{"message":"Server Error","status":"502"}'
SHA, PARENT = "a" * 40, "b" * 40
GOOD_LOG = "Temporary failure resolving 'x'\n##[error]Process completed with exit code 100."


class FactGuard(unittest.TestCase):
    """`self.answer` is what the fake gh gives next as (rc, stdout); every read is recorded."""
    def setUp(self):
        PC._FACTS.update(d={}, dirty=False, gone=set())
        PC._DRAFT_CACHE.clear()
        PC.TICK.clear()
        self.calls, self.answer = [], (1, ERR)
        patches = [mock.patch.object(PC, "sh_rc", self.fake_rc), mock.patch.object(PC, "STATE", Path(tempfile.mkdtemp()))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def fake_rc(self, *cmd, **kw):
        self.calls.append(cmd)
        return self.answer[0], self.answer[1], ""

    def facts(self):
        return {k: v for k, v in PC._facts_load().items() if k != PC.FACTS_USED}

    def assertRereads(self, read, *, bad):
        """A bad answer stores nothing and the next call reads again; a good answer afterwards is stored."""
        for answer in bad:
            self.answer = answer
            self.calls.clear()
            self.assertFalse(read())
            self.assertEqual(self.facts(), {}, f"stored a fact from {answer!r}")
            read()
            self.assertGreaterEqual(len(self.calls), 2, "the failed read was not retried")

    def test_infra_verdict_failed_read_is_not_stored(self):
        self.assertRereads(lambda: PC.infra_verdict(11), bad=[(1, ERR), (0, "")])
        self.answer = (0, GOOD_LOG)
        self.assertIs(PC.infra_verdict(11), True)
        self.assertEqual(len(self.facts()), 1)

    def test_job_failures_failed_read_is_not_stored_and_the_key_carries_the_parser_tag(self):
        self.assertRereads(lambda: PC.job_failures(11), bad=[(1, ERR), (0, "")])
        self.answer = (0, "Process completed with exit code 1.")
        self.assertEqual(PC.job_failures(11), [])                       # a real answer: no usable parse
        self.assertEqual(list(self.facts()), [f"ftests:{PC.FTESTS_TAG}:11"])

    def test_run_of_job_error_bodies_are_not_stored(self):
        self.assertRereads(lambda: PC.run_of_job(11)[0], bad=[(1, ERR), (0, ERR)])
        by_url = {"/actions/jobs/": (0, "555"), "/actions/runs/": (0, "not a workflow path")}   # the id is good, the path is not
        self.fake_rc = lambda *cmd, **kw: by_url[next(k for k in by_url if k in cmd[2])] + ("",)
        with mock.patch.object(PC, "sh_rc", self.fake_rc):
            self.assertEqual(PC.run_of_job(11), ("555", ""))
            by_url["/actions/runs/"] = (0, ".github/workflows/ci.yml")
            self.assertEqual(PC.run_of_job(11), ("555", ".github/workflows/ci.yml"))
        self.assertEqual(sorted(self.facts()), ["jobrun-id:11", "runpath:555"])

    def test_in_main_now_never_stores_an_error_body_as_notmain(self):
        PC.TICK["main"] = "9" * 40
        for answer in ((1, ERR), (0, ERR), (0, "")):
            self.answer = answer
            PC.TICK["reads"] = {}
            self.assertFalse(PC._in_main_now(SHA))
            self.assertEqual(self.facts(), {}, answer)
        self.answer = (0, "diverged")
        PC.TICK["reads"] = {}
        self.assertFalse(PC._in_main_now(SHA))
        self.assertEqual(list(self.facts()), [f"notmain:{SHA}:{'9' * 40}"])

    def test_commit_row_rc_and_shape_are_checked(self):
        bad = [(1, f"{SHA}\t{PARENT}\t3\tsubject"), (0, ERR), (0, f"short\t{PARENT}\t3\tsubject"),
               (0, f"{SHA}\tnot-a-sha\t3\tsubject"), (0, f"{SHA}\t{PARENT}\tmany\tsubject")]
        self.assertRereads(lambda: PC._commit_row(SHA), bad=bad)
        self.answer = (0, f"{SHA}\t{PARENT}\t3\tsubject")
        self.assertEqual(PC._commit_row(SHA), (SHA, PARENT, "3", "subject"))
        self.assertEqual(list(self.facts()), [SHA])

    def test_an_empty_annotations_body_of_a_completed_red_run_is_a_stored_false(self):
        self.answer = (0, "")
        self.assertFalse(PC.draft_gated(7))
        self.assertEqual(self.facts(), {"draft-gate:7": False})          # final: the run is complete (#314)

    def test_draft_gated_is_asked_only_for_red_checks(self):
        ctx = [{"name": n, "conclusion": c, "status": "COMPLETED", "startedAt": "2026-12-08T01:00:00Z",
                "databaseId": i} for i, (n, c) in enumerate([("ok", "SUCCESS"), ("bad", "FAILURE"),
                                                               ("skip", "SKIPPED"), ("slow", "TIMED_OUT")], 1)]
        ctx.append({"name": "running", "conclusion": None, "status": "IN_PROGRESS", "startedAt": "x", "databaseId": 9})
        pr = {"number": 7, "headRefOid": SHA, "isDraft": False,
              "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": ctx}}}}]}}
        with mock.patch.object(PC, "draft_gated", return_value=True) as gated:   # True: all() asks every red
            PC.ci_state(pr)
        self.assertEqual(sorted(c.args[0] for c in gated.call_args_list), [2, 4])   # FAILURE and TIMED_OUT only

    def test_draft_gate_and_contains_fix_store_only_good_reads(self):
        self.answer = (1, ERR)
        self.assertFalse(PC.draft_gated(5))
        self.assertEqual(self.facts(), {})
        PC._DRAFT_CACHE.clear()                                          # the next tick
        self.answer = (0, "draft: mark ready for review")
        self.assertTrue(PC.draft_gated(5))
        self.assertEqual(self.facts(), {"draft-gate:5": True})
        PC._FACTS.update(d={}, dirty=False)
        self.assertRereads(lambda: PC.contains_fix(SHA, PARENT), bad=[(1, ERR), (0, ERR)])
        self.answer = (0, "ahead")
        self.assertTrue(PC.contains_fix(SHA, PARENT))
        self.assertEqual(list(self.facts()), [f"fix:{PARENT}:{SHA}"])

    def test_pr_files_are_stored_only_when_the_head_is_still_the_one_read_at(self):
        def gh(*cmd, **kw):
            self.calls.append(cmd)
            return (0, "x.py\ny.py", "") if cmd[2].endswith("/files") else (0, self.head, "")
        self.head = "c" * 40                                            # the PR moved while the files were read
        with mock.patch.object(PC, "sh_rc", gh):
            self.assertIsNone(PC.pr_files_at(7, SHA))
            self.assertEqual(self.facts(), {})
            self.head = SHA
            self.assertEqual(PC.pr_files_at(7, SHA), {"x.py", "y.py"})
        self.assertEqual(list(self.facts()), [f"files:7:{SHA}"])

    def test_the_parser_tag_follows_the_parser(self):
        other = PC.hashlib.sha1(repr(["v2"] + [x.pattern for x in (PC.FAILURES_HDR, PC.SECTION_HDR, PC.CASE_HDR,
                                                                    PC.CASE_LOC, PC.SUMMARY_LINE)]).encode("utf-8")).hexdigest()[:8]
        self.assertNotEqual(other, PC.FTESTS_TAG)


class ConcurrentFlush(unittest.TestCase):
    def test_two_ticks_flushing_keep_both_ticks_facts(self):
        with mock.patch.object(PC, "STATE", Path(tempfile.mkdtemp())):
            PC._FACTS.update(d=None, dirty=False, gone=set())
            PC.fact_put("tick-a", 1)                                    # tick A loaded the (empty) file first
            tick_a = PC._FACTS["d"]
            PC._FACTS.update(d=None, dirty=False)                       # tick B: its own copy
            PC.fact_put("tick-b", 2)
            PC.facts_flush()                                            # B writes first
            PC._FACTS.update(d=tick_a, dirty=True)
            PC.facts_flush()                                            # A writes second: must not drop B's fact
            disk = json.loads((PC.STATE / PC.FACTS_FILE).read_text(encoding="utf-8"))
        self.assertEqual({k: v for k, v in disk.items() if k != PC.FACTS_USED}, {"tick-a": 1, "tick-b": 2})

    def test_a_fact_pruned_here_is_not_resurrected_from_the_disk(self):
        with mock.patch.object(PC, "STATE", Path(tempfile.mkdtemp())):
            PC._FACTS.update(d=None, dirty=False, gone=set())
            PC.fact_put("files:9:" + SHA, ["a.py"])
            PC.facts_flush()
            PC.facts_prune(set())                                       # PR 9 closed
            PC.facts_flush()
            disk = json.loads((PC.STATE / PC.FACTS_FILE).read_text(encoding="utf-8"))
        self.assertNotIn("files:9:" + SHA, disk)


if __name__ == "__main__":
    unittest.main()
