"""stack-land inflight_overlap on locale JSON (#220): a candidate sharing `*/src/i18n/locales/*.json` with an in-flight
member defers only when the same key changed on both sides, the file does not parse, or git's textual 3-way merge of
the file conflicts (fail closed). Blobs come from a fake git; the textual merge is the real `git merge-file`."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, json, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_loc", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_loc", loader))
loader.exec_module(SL)
F = "autobot-frontend/src/i18n/locales/en.json"


def doc(**kw):
    base = {"a": "1", "b": "2", "c": "3", "d": "4", "e": "5", "f": "6", "g": "7"}
    return json.dumps({**base, **kw}, indent=2) + "\n"


class Locale(unittest.TestCase):
    def setUp(self):
        self.blobs = {"main": doc()}                       # ref -> file text; "bad" refs absent
        self.state = {"s1": {"prs": [{"pr": 7, "head": "hm"}]}}
        p = [mock.patch.object(SL, "git", side_effect=self.git), mock.patch.object(SL, "fetch_heads"),
             mock.patch.object(SL, "stack_state", side_effect=self.state.get)]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def git(self, *a, **k):
        if a[0] == "merge-base":
            return 0, ("main" if "origin/main" in a else "main") + "\n", ""
        if a[0] == "show":
            ref = a[1].split(":")[0]
            return (0, self.blobs[ref], "") if ref in self.blobs else (1, "", "missing")
        return 0, "", ""

    def clash(self, ours, theirs, files=(F,)):
        self.blobs.update(hn=ours, hm=theirs)
        return SL.inflight_overlap(5, list(files), [("s1", {7: set(files)})], "hn")

    def test_disjoint_keys_with_a_clean_textual_merge_are_not_deferred(self):
        self.assertEqual(self.clash(doc(a="X"), doc(g="Y")), "")

    def test_the_same_key_changed_on_both_sides_defers(self):
        why = self.clash(doc(c="X"), doc(c="Y"))
        self.assertIn("shares " + F + " with #7 of in-flight stack s1", why)
        self.assertIn("both change key c", why)

    def test_a_textual_merge_conflict_on_disjoint_keys_defers(self):
        why = self.clash(doc(h="1"), doc(i="2"))               # both append after "g": the same hunk
        self.assertIn("textual 3-way merge would conflict", why)

    def test_a_file_that_does_not_parse_defers(self):
        self.assertIn("does not parse as JSON", self.clash("{ nope", doc(g="Y")))

    def test_an_unreadable_file_or_head_defers(self):
        self.blobs.update(hn=doc(a="X"))
        self.assertIn("unreadable", SL.inflight_overlap(5, [F], [("s1", {7: {F}})], "hn"))     # no blob for hm
        self.assertIn("unreadable", SL.inflight_overlap(5, [F], [("s1", {7: {F}})], None))
        self.state["s1"] = None
        self.assertIn("unreadable", SL.inflight_overlap(5, [F], [("s1", {7: {F}})], "hn"))

    def test_a_replaced_subtree_clashes_with_a_changed_child(self):
        a = json.dumps({"x": {"y": "1"}}, indent=2) + "\n"
        self.blobs["main"] = a
        why = self.clash(json.dumps({"x": "flat"}, indent=2) + "\n", json.dumps({"x": {"y": "2"}}, indent=2) + "\n")
        self.assertIn("both change key", why)

    def test_other_shared_files_and_non_locale_json_still_defer(self):
        self.blobs.update(hn=doc(a="X"), hm=doc(g="Y"))
        for f in ("scripts/stack-land", "package.json", "src/i18n/other/en.json"):
            self.assertIn("shares " + f, SL.inflight_overlap(5, [f, F], [("s1", {7: {f, F}})], "hn"))

    def test_changed_keys_and_clash_are_pure(self):
        self.assertEqual(SL.locale_changed_keys('{"a": {"b": 1}}', '{"a": {"b": 2}, "c": 1}'), {("a", "b"), ("c",)})
        self.assertIsNone(SL.locale_changed_keys("[1]", "{}"))
        self.assertEqual(SL.locale_key_clash({("a", "b")}, {("c",)}), "")
        self.assertEqual(SL.locale_key_clash({("a", "b")}, {("a",)}), "a.b")


if __name__ == "__main__":
    unittest.main()
