"""stack-land attribution of a pathless test name and of a bare basename (#244): a unique member file attributes,
0 or 2+ candidates stay unattributed (the partial land is still refused by case_refusal)."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, unittest
from unittest import mock
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ld = importlib.machinery.SourceFileLoader("sl_pathless", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_pathless", ld))
ld.exec_module(SL)
A, B = "pkg/test_a.py", "other/test_b.py"
FILES = {1: {A}, 2: {B}, 3: {"docs/x.md"}}


def res_of(header, fails=()):
    return {"fails": list(fails), "ptail": [], "atail": [], "fblk": [], "blocks": [
        {"name": header, "lines": ["tests/conftest.py:9: in fixture", "E   boom"]}], "extra": [], "lint": []}


def who(res, defines=None, files=FILES):
    return [c["who"] for c in SL.attribute_cases(res, files, set(), defines)]


def refusal(res, defines=None, files=FILES):
    cases = SL.attribute_cases(res, files, set(), defines)
    return SL.case_refusal([{"name": "j", "conclusion": "failure", "who": {1: [A]}, "gap": "", "cases": cases}])


class Pathless(unittest.TestCase):
    def test_summary_line_with_one_path_attributes(self):
        r = res_of("test_x", [f"{A}::test_x - boom"])
        self.assertEqual(who(r), [{1: [A]}])

    def test_teardown_header_resolves_through_the_summary(self):
        r = res_of("ERROR at teardown of test_x", [f"{A}::Cls::test_x[p1] - boom"])
        self.assertEqual(who(r), [{1: [A]}])

    def test_summary_naming_a_non_member_file_stays_unattributed(self):
        r = res_of("test_x", ["elsewhere/test_z.py::test_x - boom"])
        self.assertEqual(who(r), [{}])

    def test_def_search_with_one_member_file_attributes(self):
        r = res_of("test_x")
        self.assertEqual(who(r, defines=lambda n: {A} if n == "test_x" else set()), [{1: [A]}])

    def test_def_search_with_zero_matches_stays_unattributed_and_refuses(self):
        r = res_of("test_x")
        self.assertEqual(who(r, defines=lambda n: set()), [{}])
        self.assertIn("name no file a member changes", refusal(r, defines=lambda n: set()))

    def test_def_search_with_two_matches_stays_unattributed_and_refuses(self):
        r = res_of("test_x")
        self.assertEqual(who(r, defines=lambda n: {A, B}), [{}])
        self.assertIn("test_x name no file a member changes", refusal(r, defines=lambda n: {A, B}))

    def test_summary_with_two_paths_falls_back_to_the_def_search(self):
        r = res_of("test_x", [f"{A}::test_x - b", f"ERROR {B}::test_x - b"])
        self.assertEqual(who(r), [{}])
        self.assertEqual(who(r, defines=lambda n: {B}), [{2: [B]}])

    def test_no_resolver_and_no_summary_is_unattributed(self):
        self.assertEqual(who(res_of("test_x")), [{}])

    def test_tip_defines_greps_def_and_async_def_in_member_py_files(self):
        with mock.patch.object(SL, "git", return_value=(0, f"tip:{A}\n", "")) as g:
            self.assertEqual(SL.tip_defines({"tip": "tip"}, FILES)("test_x"), {A})
        args = g.call_args.args
        self.assertIn("(async\\s+)?def\\s+test_x\\b", " ".join(args))
        self.assertEqual(sorted(args[-2:]), sorted([A, B]))
        with mock.patch.object(SL, "git", return_value=(1, "", "")):
            self.assertEqual(SL.tip_defines({"tip": "tip"}, FILES)("test_x"), set())


class Basename(unittest.TestCase):
    def attr(self, text, files):
        return SL.attribute({"fails": [], "ptail": [], "atail": [], "fblk": [text]}, files, with_blocks=True)

    def test_unique_suffix_match_attributes(self):
        files = {1: {"autobot_shared/env_registry.py"}, 2: {"docs/x.md"}}
        self.assertEqual(self.attr("E   assert env_registry.py", files), {1: ["autobot_shared/env_registry.py"]})

    def test_bare_file_equal_to_the_basename_attributes(self):
        self.assertEqual(self.attr("E x conftest.py", {1: {"conftest.py"}}), {1: ["conftest.py"]})

    def test_zero_matches_stay_unattributed(self):
        self.assertEqual(self.attr("E   env_registry.py", {1: {"autobot_shared/other.py"}}), {})

    def test_two_matches_stay_unattributed_across_and_within_members(self):
        self.assertEqual(self.attr("E env_registry.py", {1: {"a/env_registry.py"}, 2: {"b/env_registry.py"}}), {})
        self.assertEqual(self.attr("E env_registry.py", {1: {"a/env_registry.py", "b/env_registry.py"}}), {})

    def test_a_longer_name_is_not_a_suffix_match(self):
        self.assertEqual(self.attr("E env_registry.py", {1: {"a/my_env_registry.py"}}), {})

    def test_basename_feeds_the_case_decision(self):
        files = {1: {"autobot_shared/env_registry.py"}}
        r = {"fails": [], "ptail": [], "atail": [], "fblk": [], "extra": [], "lint": [],
             "blocks": [{"name": "test_y", "lines": ["E   assert env_registry.py"]}]}
        self.assertEqual(refusal(r, files=files), "")
        r["blocks"][0]["lines"] = ["E   assert nothing_here.py"]
        self.assertIn("test_y name no file a member changes", refusal(r, files=files))


if __name__ == "__main__":
    unittest.main()
