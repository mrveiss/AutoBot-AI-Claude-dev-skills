"""ledger hold scopes (#234): every accepted spelling is stored as the canonical `lg:hold:pr:<n>` that stack-land's
admission reads, an unknown shape is refused with a usage error and never stored, unhold and the queue keys normalise
the same way, and `holds` marks a legacy key nothing reads. No redis: the hold transaction is a recorder."""
import contextlib, importlib.machinery, importlib.util, io, unittest
from pathlib import Path
from unittest import mock

import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("ledger_hold_scope", str(SCRIPTS / "ledger"))
LG = importlib.util.module_from_spec(importlib.util.spec_from_loader("ledger_hold_scope", ld))
ld.exec_module(LG)
sl = importlib.machinery.SourceFileLoader("stack_land_hold_scope", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_hold_scope", sl))
sl.exec_module(SL)
SPELLINGS = (["pr 123", "r"], ["pr:123", "r"], ["#123", "r"], ["PR 123", "r"], ["pr", "123", "r"], ["pr:0123", "r"])


class Args:
    def __init__(self, words, **kw):
        self.words, self.ttl, self.steal, self.force = words, "2h", None, None
        self.__dict__.update(kw)


class FakeR:
    def __init__(self, keys=()):
        self.keys = set(keys)

    def exists(self, k):
        return k in self.keys

    def scan_iter(self, pat):
        return [k for k in self.keys if k.startswith(pat.rstrip("*"))]

    def hgetall(self, k):
        return {"reason": "r", "by": "me", "since": "1"}

    def ttl(self, k):
        return 3600

    def zrange(self, *a):
        return []


class HoldScopes(unittest.TestCase):
    def hold(self, words):
        taken = []
        take = lambda r, a, key, mine: taken.append(key) or ("taken", {}, 0)
        with mock.patch.object(LG, "_hold_fifo", side_effect=take), \
                mock.patch.object(LG, "me", return_value="me"), mock.patch.object(LG, "ev"), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = LG.cmd_hold(FakeR(), Args(words))
        return rc, taken

    def test_every_accepted_spelling_stores_the_canonical_key(self):
        for words in SPELLINGS:
            self.assertEqual(self.hold(words), (0, ["lg:hold:pr:123"]), words)

    def test_other_known_scopes_keep_their_keys(self):
        for words, key in ((["merges", "r"], "lg:hold:merges"), (["trainmaster", "r"], "lg:hold:trainmaster"),
                           (["ci-slot", "5", "r"], "lg:hold:ci-slot:5"), (["ci-slot:5", "r"], "lg:hold:ci-slot:5")):
            self.assertEqual(self.hold(words), (0, [key]), words)

    def test_an_unknown_shape_or_a_missing_reason_is_refused_and_never_stored(self):
        for words in (["pr", "123"], ["pr123", "r"], ["pr:abc", "r"], ["somewhere", "r"], ["#", "r"], ["pr:123"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc, taken = self.hold(words)
            self.assertEqual((rc, taken), (2, []), words)
            self.assertIn("ledger hold:", err.getvalue())

    def test_unhold_and_the_queue_keys_normalise_the_same_way(self):
        for words in (["pr 123"], ["pr:123"], ["#123"], ["pr", "123"]):
            deleted = []
            with mock.patch.object(LG, "_hold_txn", side_effect=lambda r, key, mine, steal, w: deleted.append(key)
                                   or (True, {"by": "me"})), mock.patch.object(LG, "me", return_value="me"), \
                    mock.patch.object(LG, "ev"), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(LG.cmd_unhold(FakeR(), Args(words)), 0)
            self.assertEqual(deleted, ["lg:hold:pr:123"], words)
        self.assertEqual(LG._queue_keys("pr 123"), ("lg:holdq:pr:123", "lg:holdq_seen:pr:123"))
        self.assertEqual(LG._queue_keys("merges"), ("lg:holdq:merges", "lg:holdq_seen:merges"))

    def test_unhold_refuses_an_unknown_scope_and_releases_a_legacy_key(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(LG, "me", return_value="me"):
            self.assertEqual(LG.cmd_unhold(FakeR(), Args(["somewhere"])), 2)
        self.assertIn("unrecognised scope", err.getvalue())
        deleted = []
        with mock.patch.object(LG, "_hold_txn", side_effect=lambda r, key, mine, steal, w: deleted.append(key)
                               or (True, {"by": "me"})), mock.patch.object(LG, "me", return_value="me"), \
                mock.patch.object(LG, "ev"), contextlib.redirect_stdout(io.StringIO()):
            LG.cmd_unhold(FakeR({"lg:hold:pr 123"}), Args(["pr 123"]))
        self.assertEqual(deleted, ["lg:hold:pr 123", "lg:hold:pr:123"])

    def test_holds_prints_the_canonical_row_and_marks_a_legacy_key(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            LG.cmd_holds(FakeR({"lg:hold:pr:123", "lg:hold:pr 7"}), None)
        rows = out.getvalue().splitlines()
        self.assertTrue(any(r.startswith("pr:123 ") for r in rows), rows)
        self.assertTrue(any(r.startswith("pr 7 (IGNORED") for r in rows), rows)

    def test_stack_land_admission_refuses_a_pr_held_through_each_spelling(self):
        facts = {"state": "OPEN", "isDraft": False, "baseRefName": "main", "mergeable": "MERGEABLE",
                 "headRefOid": "a" * 40, "labels": []}
        for words in SPELLINGS:
            stored = self.hold(words)[1]
            redis = FakeR(stored)
            pcm = mock.Mock()
            pcm._redis.return_value = redis
            pcm.review_ok.return_value = True
            pcm.sh_rc.return_value = (0, "", "")
            with mock.patch.object(SL, "pc", return_value=pcm), \
                    mock.patch.object(SL, "thread_problems", return_value=[]):
                self.assertIn("ledger hold pr:123 is set", SL.admission_problems(123, facts), words)
                self.assertNotIn("ledger hold pr:124 is set", SL.admission_problems(124, facts), words)


if __name__ == "__main__":
    unittest.main()
