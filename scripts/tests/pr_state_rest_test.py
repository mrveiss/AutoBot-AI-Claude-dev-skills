"""PR state over REST (dev-skills #167): one shared accessor, one read per PR per build, rate limits name the quota.
Fakes only: a counting gh runner stands in for the network."""
import importlib.machinery, importlib.util, json, time, unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]


def load(name, fname):
    ld = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / fname))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, ld))
    ld.exec_module(mod)
    return mod


PS = load("pr_state_rest", "pr_state.py")
SL = load("sl_rest", "stack-land")
REPO = SL.REPO


def pull(n, head="a" * 40):
    return {"number": n, "state": "open", "draft": False, "mergeable": True, "title": f"t{n}",
            "labels": [{"name": "x"}],
            "head": {"sha": head, "ref": f"b{n}", "user": {"login": "u"},
                     "repo": {"full_name": REPO, "owner": {"login": "mrveiss"}}},
            "base": {"ref": "main", "repo": {"full_name": REPO}}}


class FakeGh:
    """A counting `gh` with gh()'s signature: GET paths answer from `pulls`/canned replies, everything is logged."""
    def __init__(self, pulls=(), fail=None):
        self.calls, self.pulls, self.fail = [], {p["number"]: p for p in pulls}, fail

    def __call__(self, *args, timeout=0):
        self.calls.append(args)
        path = args[1]
        if self.fail and path in self.fail:
            return NS(returncode=1, stdout="", stderr=self.fail[path])
        if path.endswith("/rate_limit") or path == "rate_limit":
            return NS(returncode=0, stdout=str(int(time.time()) + 600), stderr="")
        if "/pulls/" in path:
            return NS(returncode=0, stdout=json.dumps(self.pulls[int(path.rsplit("/", 1)[1])]), stderr="")
        if "check-runs" in path:
            return NS(returncode=0, stdout="smoke-test\tcompleted\tsuccess\nlint\tin_progress\t\n", stderr="")
        return NS(returncode=0, stdout="ci/legacy\tfailure\n", stderr="")

    def count(self, needle):
        return sum(1 for c in self.calls if needle in c[1])


class RestAccessor(unittest.TestCase):
    def setUp(self):
        PS.reset_cache()
        self.addCleanup(setattr, PS, "RUNNER", None)
        self.addCleanup(PS.reset_cache)

    def install(self, fake):
        PS.RUNNER = fake
        return fake

    def test_record_uses_graphql_era_field_names_from_rest(self):
        self.install(FakeGh([pull(5)]))
        rec = PS.pr_record(REPO, 5)
        got = (rec["state"], rec["mergeable"], rec["headRefOid"], rec["baseRefName"], rec["isCrossRepository"])
        self.assertEqual(got, ("OPEN", "MERGEABLE", "a" * 40, "main", False))
        self.assertEqual(rec["headRepositoryOwner"], {"login": "mrveiss"})

    def test_rollup_merges_check_runs_and_statuses(self):
        self.install(FakeGh([pull(5)]))
        rows = {r["name"]: r["state"] for r in PS.pr_rollup(REPO, 5)}
        self.assertEqual(rows, {"smoke-test": "SUCCESS", "lint": "PENDING", "ci/legacy": "FAILURE"})

    def test_build_of_eight_members_reads_each_pr_once(self):
        fake = self.install(FakeGh([pull(n, f"{n:040x}") for n in range(1, 9)]))
        with mock.patch.object(SL, "pr_state_mod", return_value=PS):
            for _plan_precheck_sync_dispatch in range(4):          # the four phases that all ask for the facts
                for n in range(1, 9):
                    SL.pr_facts(n)
        self.assertEqual(fake.count("/pulls/"), 8)
        self.assertFalse([c for c in fake.calls if "graphql" in c or "view" in c])

    def test_rollup_is_read_once_per_pr_and_head_and_forget_rereads(self):
        fake = self.install(FakeGh([pull(5)]))
        PS.pr_rollup(REPO, 5), PS.pr_rollup(REPO, 5), PS.pr_rollup(REPO, 5, "a" * 40)
        self.assertEqual((fake.count("check-runs"), fake.count("/status"), fake.count("/pulls/")), (1, 1, 1))
        PS.forget(REPO, 5)
        PS.pr_rollup(REPO, 5)
        self.assertEqual((fake.count("check-runs"), fake.count("/pulls/")), (2, 2))

    def test_a_known_head_needs_no_pr_read(self):
        fake = self.install(FakeGh())
        PS.pr_rollup(REPO, 9, "b" * 40)
        self.assertEqual(fake.count("/pulls/"), 0)

    def test_merged_and_closed_states(self):
        p = pull(6)
        p.update(state="closed", merged=True, merge_commit_sha="c" * 40)
        self.install(FakeGh([p]))
        rec = PS.pr_record(REPO, 6)
        self.assertEqual((rec["state"], rec["mergeCommit"]), ("MERGED", "c" * 40))


class RateLimitMessages(unittest.TestCase):
    def setUp(self):
        PS.reset_cache()
        self.addCleanup(setattr, PS, "RUNNER", None)

    def test_quota_names(self):
        self.assertEqual(PS.quota_of("GraphQL: API rate limit already exceeded for user ID 1."), "graphql")
        self.assertEqual(PS.quota_of("HTTP 403: API rate limit exceeded for user ID 1"), "core")
        self.assertEqual(PS.quota_of("HTTP 403: You have exceeded a secondary rate limit"), "secondary")
        self.assertIsNone(PS.quota_of("HTTP 404: Not Found"))

    def test_core_rate_limit_names_quota_and_reset(self):
        PS.RUNNER = FakeGh(fail={f"repos/{REPO}/pulls/5": "HTTP 403: API rate limit exceeded for user ID 1"})
        with self.assertRaises(PS.PRStateError) as e:
            PS.pr_record(REPO, 5)
        msg = str(e.exception)
        self.assertIn("core rate limit exceeded", msg)
        self.assertRegex(msg, r"resets \d\d:\d\d:\d\dZ \(in \d+s\)")

    def test_secondary_limit_says_no_reset_is_published(self):
        PS.RUNNER = FakeGh(fail={f"repos/{REPO}/pulls/5": "You have exceeded a secondary rate limit"})
        with self.assertRaises(PS.PRStateError) as e:
            PS.pr_record(REPO, 5)
        self.assertIn("secondary rate limit exceeded; no reset time is published", str(e.exception))

    def test_other_failures_keep_their_text_and_stack_land_dies_with_the_message(self):
        PS.RUNNER = FakeGh(fail={f"repos/{REPO}/pulls/5": "HTTP 404: Not Found"})
        with mock.patch.object(SL, "pr_state_mod", return_value=PS), self.assertRaises(SystemExit) as e:
            SL.pr_facts(5)
        self.assertEqual(e.exception.code, 1)
        PS.RUNNER = FakeGh(fail={f"repos/{REPO}/pulls/5": "API rate limit exceeded"})
        with mock.patch.object(SL, "pr_state_mod", return_value=PS), mock.patch("builtins.print") as pr, \
                self.assertRaises(SystemExit):
            SL.pr_facts(5)
        self.assertIn("core rate limit exceeded", pr.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
