"""ledger hold scopes (#234): every accepted spelling is stored as the canonical `lg:hold:pr:<n>` that stack-land's
admission reads, an unknown shape is refused with a usage error and never stored, unhold and the queue keys normalise
the same way, and `holds` marks a legacy key nothing reads. No redis: the hold transaction is a recorder."""
import contextlib, importlib.machinery, importlib.util, io, os, sys, unittest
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

    def refused(self, words):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc, taken = self.hold(words)
        self.assertEqual((rc, taken), (2, []), words)
        return err.getvalue()

    def test_a_scope_without_a_reason_names_the_missing_reason(self):
        for words in (["pr", "123"], ["pr 123"], ["pr:123"], ["#123"], ["PR", "0123"]):
            msg = self.refused(words)
            self.assertIn("needs a reason", msg, words)
            self.assertNotIn("unrecognised", msg, words)

    def test_one_scope_id_per_hold(self):
        for words in (["pr", "12", "34"], ["pr:12", "34", "56"], ["#12", "34"], ["pr:12", "#34"], ["pr:12", "404"]):
            self.assertIn("one scope id per hold", self.refused(words), words)
        for words, key in ((["pr:12", "3", "shards", "red"], "lg:hold:pr:12"),
                           (["pr:12", "#231 must land first"], "lg:hold:pr:12"),
                           (["pr:12", "#34", "x"], "lg:hold:pr:12"),
                           (["pr", "12", "#34", "reason"], "lg:hold:pr:12"),
                           (["pr", "12", "since", "34", "builds"], "lg:hold:pr:12"),
                           (["pr", "12", "34", "shards", "red"], "lg:hold:pr:12"),
                           (["merges", "30", "min", "freeze"], "lg:hold:merges"),
                           (["ci-slot:5", "30", "min"], "lg:hold:ci-slot:5")):
            self.assertEqual(self.hold(words), (0, [key]), words)

    def test_the_separator_is_one_colon_or_whitespace_and_case_is_folded(self):
        for text in ("pr::12", "pr: 12", "pr :12", "pr:", "#12x", "Merges ", "MERGES"):
            want = "merges" if text.strip().lower() == "merges" else None
            self.assertEqual(LG.normalise_scope(text), want, text)
        for text in ("pr  12", "PR\t12", "CI-Slot:5"):
            self.assertIn(LG.normalise_scope(text), ("pr:12", "ci-slot:5"), text)

    def run_main(self, argv):
        out, got = io.StringIO(), {}
        # COLUMNS pinned wide: the epilog never wraps
        with mock.patch.object(sys, "argv", ["ledger"] + argv), mock.patch.object(LG, "conn"), \
                mock.patch.dict(os.environ, {"COLUMNS": "10000"}), \
                mock.patch.object(LG, "cmd_hold", side_effect=lambda r, a: got.update(words=a.words) or 0), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                rc = LG.main()
            except SystemExit as e:
                rc = e.code
        return rc, got, out.getvalue()

    def test_an_unquoted_hash_is_a_shell_comment_and_the_help_says_to_quote_it(self):
        # `ledger hold #123 r` reaches the parser as `ledger hold`: refused, nothing stored
        rc, got, _ = self.run_main(["hold"])
        self.assertEqual((rc, got), (2, {}))
        self.assertEqual(self.run_main(["hold", "#123", "r"])[:2], (0, {"words": ["#123", "r"]}))
        rc, _, text = self.run_main(["hold", "--help"])
        flat = " ".join(text.split())
        self.assertEqual(rc, 0)
        self.assertIn("usage: ledger hold [-h] [--ttl TTL] [--steal REASON] SCOPE REASON...", flat)
        self.assertNotIn("[SCOPE REASON ...]", flat)
        unhold = " ".join(self.run_main(["unhold", "--help"])[2].split())
        self.assertIn("usage: ledger unhold [-h] [--force REASON] SCOPE [ID]", unhold)
        self.assertTrue(unhold.endswith(" ".join(LG.UNHOLD_USAGE.split())), unhold)
        self.assertNotIn(" ".join(LG.HOLD_USAGE.split()), unhold)
        self.assertIn(" ".join(LG.HOLD_USAGE.split()), flat)
        self.assertIn("'#<n>'", LG.HOLD_USAGE)
        self.assertIn("joined with spaces", LG.HOLD_USAGE)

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
        deleted, events = [], []
        with mock.patch.object(LG, "_hold_txn", side_effect=lambda r, key, mine, steal, w: deleted.append(key)
                               or (True, {"by": "me"})), mock.patch.object(LG, "me", return_value="me"), \
                mock.patch.object(LG, "ev", side_effect=lambda r, t, **kw: events.append((t, kw["scope"]))), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(LG.cmd_unhold(FakeR({"lg:hold:pr 123"}), Args(["pr 123"])), 0)
        self.assertEqual(deleted, ["lg:hold:pr 123"])      # the canonical key is absent: no second "was not held"
        self.assertEqual(events, [("unhold", "pr 123")])

    def test_holds_prints_the_canonical_row_and_marks_a_legacy_key(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            LG.cmd_holds(FakeR({"lg:hold:pr:123", "lg:hold:pr 7"}), None)
        rows = out.getvalue().splitlines()
        self.assertTrue(any(r.startswith("pr:123 ") for r in rows), rows)
        self.assertTrue(any(r.startswith("pr 7 (IGNORED") for r in rows), rows)

    def test_holds_reads_a_legacy_queue_under_its_raw_scope(self):
        class Queued(FakeR):
            def hgetall(self, k):
                return {"w1": str(__import__("time").time())} if k == "lg:holdq_seen:pr 7" else {}

            def zrange(self, *a):
                return ["w1"] if a[0] == "lg:holdq:pr 7" else []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            LG.cmd_holds(Queued({"lg:holdq:pr 7"}), None)
        self.assertIn("QUEUE: 1. w1", out.getvalue())
        self.assertIn("pr 7 (IGNORED", out.getvalue())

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
