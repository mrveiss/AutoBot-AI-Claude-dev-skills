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
REAL_FETCH = SL.fetch_overlap                                   # before any test patches it
F = "autobot-frontend/src/i18n/locales/en.json"


def doc(**kw):
    base = {"a": "1", "b": "2", "c": "3", "d": "4", "e": "5", "f": "6", "g": "7"}
    return json.dumps({**base, **kw}, indent=2) + "\n"


class Locale(unittest.TestCase):
    def setUp(self):
        self.blobs = {"main": doc()}                       # ref -> file text; absent refs = the file is absent there
        self.bases = {}                                    # ref -> its merge base with main / with the other head
        self.rc = {}                                       # git subcommand -> forced return code
        SL._LOCALE_CLASH.clear()
        SL._OVERLAP_FETCHED.clear()
        self.state = {"s1": {"prs": [{"pr": 7, "head": "hm"}]}}
        p = [mock.patch.object(SL, "git", side_effect=self.git), mock.patch.object(SL, "fetch_overlap"),
             mock.patch.object(SL, "stack_state", side_effect=self.state.get)]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def git(self, *a, **k):
        if a[0] in self.rc:
            return self.rc[a[0]], "", "forced"
        if a[0] == "merge-base":
            return 0, self.bases.get(a[1:], "main") + "\n", ""
        if a[0] == "ls-tree":
            return 0, (a[-1] + "\n" if a[-3] in self.blobs else ""), ""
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
        self.assertIn("deleted on #7", SL.inflight_overlap(5, [F], [("s1", {7: {F}})], "hn"))   # no blob for hm
        self.assertIn("unreadable", SL.inflight_overlap(5, [F], [("s1", {7: {F}})], None))
        self.state["s1"] = None
        self.assertIn("unreadable", SL.inflight_overlap(5, [F], [("s1", {7: {F}})], "hn"))

    def test_a_failed_or_empty_merge_base_defers(self):
        self.blobs.update(hn=doc(a="X"), hm=doc(g="Y"))
        self.rc["merge-base"] = 1
        self.assertIn("unreadable", SL.inflight_overlap(5, [F], [("s1", {7: {F}})], "hn"))
        self.rc.clear()
        SL._LOCALE_CLASH.clear()
        self.bases[("origin/main", "hn")] = ""                 # rc 0 with an empty sha would read the index
        self.assertIn("unreadable", SL.inflight_overlap(5, [F], [("s1", {7: {F}})], "hn"))

    def test_a_locale_file_new_on_both_sides_reads_the_base_as_empty_and_clashes_on_a_shared_key(self):
        self.blobs.pop("main")
        self.blobs.update(hn=doc(a="X"), hm=doc(a="Y"))
        self.assertIn("both change key a", self.clash(doc(a="X"), doc(a="Y")))

    def test_a_file_deleted_on_the_candidate_defers_as_deleted(self):
        self.blobs.update(hm=doc(g="Y"))
        self.assertIn("deleted on the candidate", SL.inflight_overlap(5, [F], [("s1", {7: {F}})], "hn"))

    def test_the_fetch_never_touches_the_stacks_refs(self):
        with mock.patch.object(SL, "fetch_overlap", wraps=None) as f:
            self.clash(doc(a="X"), doc(g="Y"))
        self.assertEqual(f.call_args[0][0], [(5, "hn"), (7, "hm")])
        import inspect
        self.assertNotIn("refs/stack-pr", inspect.getsource(REAL_FETCH))
        self.assertIn("refs/overlap/", inspect.getsource(REAL_FETCH))

    def test_a_pair_is_judged_once_per_planning_pass(self):
        self.blobs.update(hn=doc(a="X"), hm=doc(g="Y"))
        SL.inflight_overlap(5, [F], [("s1", {7: {F}})], "hn")
        with mock.patch.object(SL, "locale_texts", side_effect=AssertionError("re-read")):
            self.assertEqual(SL.inflight_overlap(5, [F], [("s1", {7: {F}})], "hn"), "")

    def test_a_distinct_ancestor_and_own_merge_bases_are_used(self):
        self.blobs.update(anc=doc(c="0"), bn=doc(), bm=doc(), hn=doc(a="X"), hm=doc(g="Y"))
        self.bases.update({("origin/main", "hn"): "bn", ("origin/main", "hm"): "bm", ("hn", "hm"): "anc"})
        self.assertEqual(SL.inflight_overlap(5, [F], [("s1", {7: {F}})], "hn"), "")
        seen = []
        real = SL.locale_textual_merge
        with mock.patch.object(SL, "locale_textual_merge", side_effect=lambda f, t: seen.append(t) or real(f, t)):
            SL._LOCALE_CLASH.clear()
            SL.inflight_overlap(5, [F], [("s1", {7: {F}})], "hn")
        self.assertEqual(seen[0][0], doc(c="0"))                    # the merge input is the ancestor, not main

    def test_edits_in_different_regions_merge_cleanly(self):
        far = {k: str(i) for i, k in enumerate("abcdefghijklmnopqrstuvwxyz")}
        base = json.dumps(far, indent=2) + "\n"
        self.blobs["main"] = base
        ours, theirs = dict(far, a="X"), dict(far, z="Y")
        self.assertEqual(self.clash(json.dumps(ours, indent=2) + "\n", json.dumps(theirs, indent=2) + "\n"), "")

    def test_an_empty_object_is_a_leaf(self):
        self.assertEqual(SL.locale_leaves('{"a": {}, "b": {"c": 1}}'), {("a",): {}, ("b", "c"): 1})
        self.assertEqual(SL.locale_key_clash(SL.locale_changed_keys("{}", '{"a": {}}'),
                                             SL.locale_changed_keys("{}", '{"a": {"x": 1}}')), "a")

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
