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


def refusal(res, defines=None, files=FILES, tree=()):
    cases = SL.attribute_cases(res, files, set(tree), defines)
    return SL.case_refusal([{"name": "j", "conclusion": "failure", "who": {1: [A]}, "gap": "", "cases": cases}])


class Pathless(unittest.TestCase):
    def test_summary_line_with_one_path_attributes(self):
        r = res_of("test_x", [f"{A}::test_x - boom"])
        self.assertEqual(who(r), [{1: [A]}])

    def test_teardown_header_resolves_through_the_summary(self):
        r = res_of("ERROR at teardown of test_x", [f"{A}::Cls::test_x[p1] - boom"])
        self.assertEqual(who(r), [{1: [A]}])

    def test_summary_naming_a_non_member_file_stays_unattributed_and_never_falls_back(self):
        r = res_of("test_x", ["elsewhere/test_z.py::test_x - boom"])
        self.assertEqual(who(r, defines=lambda n: {A}), [{}])

    def test_class_param_header_resolves(self):
        r = res_of("Cls.test_x[a-b]", [f"{A}::Cls::test_x[a-b] - boom"])
        self.assertEqual(who(r), [{1: [A]}])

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

    def test_summary_with_two_member_paths_is_unattributed_with_no_fallback(self):
        r = res_of("test_x", [f"{A}::test_x - b", f"{B}::test_x - b"])
        self.assertEqual(who(r, defines=lambda n: {B}), [{}])

    def test_summary_with_one_member_and_one_other_path_attributes_the_member(self):
        r = res_of("test_x", [f"{A}::test_x - b", "zzz/t.py::test_x - b"])
        self.assertEqual(who(r), [{1: [A]}])

    def test_def_in_one_member_file_and_one_non_member_file_is_unattributed(self):
        self.assertEqual(who(res_of("test_x"), defines=lambda n: {A, "zzz/t.py"}), [{}])

    def test_the_only_definition_in_the_tree_being_a_non_member_file_is_unattributed(self):
        self.assertEqual(who(res_of("test_x"), defines=lambda n: {"zzz/t.py"}), [{}])

    def test_no_resolver_and_no_summary_is_unattributed(self):
        self.assertEqual(who(res_of("test_x")), [{}])

    def test_tip_defines_greps_def_and_async_def_over_the_whole_tip(self):
        with mock.patch.object(SL, "git", return_value=(0, f"tip:{A}\ntip:zzz/t.py\n", "")) as g:
            self.assertEqual(SL.tip_defines({"tip": "tip"}, FILES)("test_x"), {A, "zzz/t.py"})
        self.assertIn("(async\\s+)?def\\s+test_x\\b", " ".join(g.call_args.args))
        self.assertIn(":(glob)**/*.py", g.call_args.args)

    def test_tip_defines_degrades_to_the_empty_set(self):
        with mock.patch.object(SL, "git", return_value=(128, "", "bad object")):
            self.assertEqual(SL.tip_defines({"tip": "nope"}, FILES)("test_x"), set())
        with mock.patch.object(SL, "git", side_effect=SL.subprocess.TimeoutExpired("git", 1)):
            self.assertEqual(SL.tip_defines({"tip": "tip"}, FILES)("test_x"), set())
        with mock.patch.object(SL, "git") as g:
            self.assertEqual(SL.tip_defines({}, FILES)("test_x"), set())
            self.assertEqual(SL.tip_defines({"tip": "tip"}, {1: {"docs/x.md"}})("test_x"), set())
        g.assert_not_called()


class Basename(unittest.TestCase):
    def attr(self, text, files, tree=...):
        tree = {f for fs in files.values() for f in fs} if tree is ... else tree
        return SL.attribute({"fails": [], "ptail": [], "atail": [], "fblk": [text]}, files, with_blocks=True, tree=tree)

    def test_no_tree_fails_closed(self):
        files = {1: {"autobot_shared/env_registry.py"}}
        self.assertEqual(self.attr("E env_registry.py", files, tree=None), {})

    def test_precheck_path_with_the_tip_tree_attributes_and_blocks_by_it(self):
        files = {1: {"autobot_shared/env_registry.py"}}
        res = {"fails": [], "ptail": ["E env_registry.py"], "atail": [], "fblk": []}
        self.assertEqual(SL.attribute(res, files, False, set(files[1])), {1: sorted(files[1])})
        self.assertEqual(SL.attribute(res, files, False, {"outside/env_registry.py", *files[1]}), {})
        self.assertEqual(SL.attribute(res, files, False, None), {})

    def test_unique_suffix_match_attributes(self):
        files = {1: {"autobot_shared/env_registry.py"}, 2: {"docs/x.md"}}
        self.assertEqual(self.attr("E   assert env_registry.py", files), {1: ["autobot_shared/env_registry.py"]})

    def test_a_generic_or_short_name_never_attributes_by_basename(self):
        self.assertEqual(self.attr("E x conftest.py", {1: {"pkg/conftest.py"}}), {})
        self.assertEqual(self.attr("E x a.py", {1: {"pkg/a.py"}}), {})

    def test_a_same_named_file_elsewhere_in_the_tip_tree_blocks_it(self):
        files = {1: {"autobot_shared/env_registry.py"}}
        r = {"fails": [], "ptail": [], "atail": [], "fblk": ["E env_registry.py"]}
        self.assertEqual(SL.attribute(r, files, with_blocks=True, tree={"x/env_registry.py", *files[1]}), {})
        self.assertEqual(SL.attribute(r, files, with_blocks=True, tree=set(files[1])), {1: sorted(files[1])})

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
        self.assertEqual(refusal(r, files=files, tree=files[1]), "")
        r["blocks"][0]["lines"] = ["E   assert nothing_here.py"]
        self.assertIn("test_y name no file a member changes", refusal(r, files=files))


class Memo(unittest.TestCase):
    def test_tip_defines_greps_once_per_function(self):
        with mock.patch.object(SL, "git", return_value=(0, f"tip:{A}\n", "")) as g:
            d = SL.tip_defines({"tip": "tip"}, FILES)
            d("test_x"), d("test_x"), d("test_y")
        self.assertEqual(g.call_count, 2)


class EndToEnd(unittest.TestCase):
    def test_attribute_red_stack_resolves_a_pathless_case_by_the_tip_def_search(self):
        st = {"id": "s1", "prs": [{"pr": 1}, {"pr": 2}], "tip": "tiprev", "landed": []}
        log = ("=== FAILURES ===\n___ ERROR at teardown of test_x ___\ntests/conftest.py:9: in fixture\nE   boom\n"
               "=== short test summary info ===\n1 failed in 1s\n")
        res = SL.parse_job_log(log + "Post job cleanup.\n")
        res["gap"] = ""
        patches = dict(ensure_scratch=None, member_files={1: {A}, 2: {B}}, run_jobs=[(5, "py", "failure")],
                       stack_graph=None, member_churn=[], tip_files={A, B}, fetch_job_log=(0, "x"),
                       upstream_only=False, parse_job_log=res, coverage_problem="")
        with mock.patch.multiple(SL, **{k: mock.Mock(return_value=v) for k, v in patches.items()}), \
                mock.patch.object(SL, "git", return_value=(0, f"tiprev:{A}\n", "")) as git:
            why, culprits, landable, files, jobs = SL.attribute_red_stack(st)
        self.assertEqual(why, "", jobs)
        git.assert_called()
        self.assertEqual(culprits, [1])
        self.assertEqual(jobs[0]["cases"][0]["who"], {1: [A]})


if __name__ == "__main__":
    unittest.main()
