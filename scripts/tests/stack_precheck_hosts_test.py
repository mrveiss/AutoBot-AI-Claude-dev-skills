"""#268: several pre-check hosts, one code path. SIDE_TEST_HOSTS lists `user@host=keypath`; the single-host trio
is a one-entry list; members spread over the hosts that pass the guard; refused only when every host is busy.
ssh is mocked."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, importlib.machinery, importlib.util, io, os, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_hosts_t", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_hosts_t", loader))
loader.exec_module(SL)
TWO = "ua@alpha.example=/k/a ub@beta.example=/k/b"
FREE = (0, "@@LOAD 1.0 12\n")


class Hosts(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"SIDE_TEST_HOSTS": TWO}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        for k in ("SIDE_TEST_HOST", "SIDE_TEST_USER", "SIDE_TEST_KEY"):
            os.environ.pop(k, None)
        self.answers = {"alpha.example": FREE, "beta.example": FREE}
        self.ran = []
        patches = {"ssh_run": self.ssh_run, "targeted_one": self.targeted_one, "known_red_verdict": lambda n: "",
                   "precheck_red_record": lambda n, v: None, "pr_facts": lambda n: {"headRefOid": "h"}}
        for k, v in patches.items():
            p = mock.patch.object(SL, k, v)
            p.start()
            self.addCleanup(p.stop)

    def host(self):
        return SL.precheck_env()[0][-1].split("@")[1]

    def ssh_run(self, script, timeout=None):
        return self.answers[self.host()]

    def targeted_one(self, n):
        self.ran.append((n, self.host()))
        return "pass"

    def run_it(self, nums):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            res = SL.targeted_run(nums)
        return res, out.getvalue()

    def test_the_list_and_the_single_host_trio_are_one_code_path(self):
        self.assertEqual(SL.precheck_hosts(), [("ua", "alpha.example", "/k/a"), ("ub", "beta.example", "/k/b")])
        del os.environ["SIDE_TEST_HOSTS"]
        os.environ.update({"SIDE_TEST_HOST": "solo.example", "SIDE_TEST_USER": "u", "SIDE_TEST_KEY": "/k"})
        self.assertEqual(SL.precheck_hosts(), [("u", "solo.example", "/k")])
        self.assertEqual(SL.precheck_env()[1], [])

    def test_a_malformed_entry_is_a_named_refusal_that_does_not_echo_it(self):
        os.environ["SIDE_TEST_HOSTS"] = "ua@alpha.example=/k/a secret-without-shape"
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as err:
            SL.precheck_hosts()
        self.assertIn("entry 2 is malformed", err.getvalue())
        self.assertNotIn("secret", err.getvalue())

    def test_both_free_the_members_are_split_across_both_hosts(self):
        res, out = self.run_it([1, 2, 3, 4])
        self.assertEqual(set(res.values()), {"pass"})
        self.assertEqual({h for _, h in self.ran}, {"alpha.example", "beta.example"})
        self.assertEqual(sorted(n for n, _ in self.ran), [1, 2, 3, 4])
        self.assertIn("[host 1 of 2]", out)
        self.assertIn("[host 2 of 2]", out)

    def test_the_least_loaded_host_gets_the_first_member(self):
        self.answers["alpha.example"] = (0, "@@LOAD 9.0 12\n")
        self.run_it([1, 2])
        self.assertEqual(dict(self.ran)[1], "beta.example")

    def test_one_busy_host_is_skipped_and_its_reason_scrubbed(self):
        self.answers["alpha.example"] = (5, "@@LOAD 30 12\n@@BUSY load 30 on 12 cpus;\n")
        res, out = self.run_it([1, 2])
        self.assertEqual({h for _, h in self.ran}, {"beta.example"})
        self.assertIn("host 1: load 30 on 12 cpus;", out)
        self.assertNotIn("alpha", out)
        self.assertNotIn("[host", out)                   # one host left: no ordinal noise

    def test_every_host_busy_refuses_naming_each_reason_and_no_host(self):
        for h in self.answers:
            self.answers[h] = (5, "@@BUSY load 30 on 12 cpus;\n")
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()) as err:
            self.run_it([1])
        self.assertEqual(cm.exception.code, SL.INFRA_RC)
        self.assertIn("host 1: load 30", err.getvalue())
        self.assertIn("host 2: load 30", err.getvalue())
        self.assertEqual(self.ran, [])

    def test_an_unreachable_host_is_refused_like_a_busy_one(self):
        self.answers["beta.example"] = (255, "no route")
        self.run_it([1])
        self.assertEqual({h for _, h in self.ran}, {"alpha.example"})

    def test_a_die_in_a_worker_thread_aborts_the_run_with_its_code_and_names_the_unfinished_members(self):
        def boom(n):
            if n == 2:
                raise SystemExit(4)
            return "pass"
        with mock.patch.object(SL, "targeted_one", boom):
            with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()) as err:
                self.run_it([1, 2, 3, 4])
        self.assertEqual(cm.exception.code, 4)
        self.assertIn("PRECHECK ABORTED at #2", err.getvalue())
        self.assertIn("members without a verdict", err.getvalue())
        self.assertNotIn("KeyError", err.getvalue())

    def test_the_guard_runs_on_every_host_and_the_run_passes_when_one_is_free(self):
        self.answers["alpha.example"] = (5, "@@BUSY load 30 on 12 cpus;\n")
        SL.precheck_reachable()
        self.answers["beta.example"] = (5, "@@BUSY load 30 on 12 cpus;\n")
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
            SL.precheck_reachable()
        self.assertEqual(cm.exception.code, SL.INFRA_RC)

    def test_scrub_removes_every_configured_host_and_user(self):
        text = "ssh ua@alpha.example failed; ub@beta.example too"
        out = SL.scrub(text)
        for word in ("alpha", "beta", "ua@", "ub@"):
            self.assertNotIn(word, out)


if __name__ == "__main__":
    unittest.main()
