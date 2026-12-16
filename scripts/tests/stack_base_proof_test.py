"""A red stack built on a partial-land commit has a PROVEN base once a green stack verified that land (#236):
`clear_untested` records the proof, `main_ci_why` reads it (and any landed green stack built on the base), a partial
land of the red stack then proceeds to attribution, and a base that can never be proven is refused once, by name."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, json, tempfile, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_base_proof", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_base_proof", loader))
loader.exec_module(SL)
REAL_RUN_INFO = SL.run_info
B, TIP, PARTIAL, MID = "b" * 40, "t" * 40, "p" * 40, "m" * 40
GREEN, RED = ["completed", "success", TIP, ""], ["completed", "failure", "", ""]     # lists, like the real run_info
NONE = SL.MainWhy(f"no completed ci.yml run at base {B[:9]}", SL.NO_RUN)


def stack(sid, **kw):
    return {"id": sid, "run_id": 5, "tip": TIP, "landed": [], "created": SL.datetime.datetime.now().isoformat(),
            "prs": [{"pr": 7, "head": "h7"}, {"pr": 8, "head": "h8"}], **kw}


class BaseProof(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        for p in (mock.patch.object(SL, "STATE", self.d),
                  mock.patch.object(SL, "direct_main_ci_why", return_value=NONE),
                  mock.patch.object(SL, "run_info", return_value=GREEN), mock.patch("builtins.print")):
            p.start()
            self.addCleanup(p.stop)

    def put(self, st):
        (self.d / f"{st['id']}.json").write_text(json.dumps(st), encoding="utf-8")

    def test_clear_untested_records_the_proven_commits_in_the_verifying_stack(self):
        self.put(stack("p1", expected_main=PARTIAL, partial_landed={"culprits": [8]}))
        (self.d / f".{SL.UNTESTED}").write_text("p1", encoding="utf-8")
        verifier = stack("v1", base=B, verifies_partial="p1", landed=[7])
        with mock.patch.object(SL, "git", return_value=(0, f"{B}\n{MID}\n", "")) as git:
            SL.clear_untested(verifier)
        git.assert_called_once()
        self.assertEqual(git.call_args.args[:2], ("rev-list", "--first-parent"))
        self.assertEqual(verifier["proves"], sorted([B, PARTIAL, MID]))
        self.assertEqual(json.loads((self.d / "v1.json").read_text(encoding="utf-8"))["proves"], verifier["proves"])
        self.assertEqual(SL.untested_since(), "")

    def test_an_unlistable_range_records_the_two_endpoints_and_a_missing_commit_warns(self):
        self.put(stack("p1", expected_main=PARTIAL))
        with mock.patch.object(SL, "git", return_value=(1, "", "bad revision")), mock.patch("builtins.print") as pr:
            self.assertEqual(SL.proven_by_verifier(stack("v1", base=B), "p1"), sorted([B, PARTIAL]))
        self.assertIn("only the two endpoints", pr.call_args.args[0])
        self.put(stack("p2"))
        with mock.patch("builtins.print") as pr:
            self.assertEqual(SL.proven_by_verifier(stack("v1", base=B), "p2"), [B])
        self.assertIn("no recorded expected_main", pr.call_args.args[0])

    def test_main_ci_why_accepts_the_recorded_proof_of_a_verifying_stack(self):
        self.put(stack("v1", proves=[B, PARTIAL]))
        for sha in (B, PARTIAL):
            self.assertEqual(SL.main_ci_why(sha), "")
        self.assertNotEqual(SL.main_ci_why("c" * 40), "")

    def test_main_ci_why_accepts_a_landed_green_stack_built_on_the_base(self):
        self.put(stack("g1", base=B, landed=[7]))
        self.assertEqual(SL.main_ci_why(B), "")

    def test_a_malformed_proves_or_state_is_skipped_not_an_error(self):
        for bad in ("b" * 40, {"b": 1}, 7, None):
            self.put(stack("g1", proves=bad))
            self.assertEqual(SL.main_ci_why(B), NONE, bad)
        (self.d / "g2.json").write_text("[1]", encoding="utf-8")
        self.assertEqual(SL.main_ci_why(B), NONE)

    def test_the_real_run_info_parsing_returns_a_list_that_the_proof_still_matches(self):
        self.put(stack("g1", base=B, landed=[7]))
        tsv = f"completed\tsuccess\t{TIP}\thttps://example.test/run/5"
        with mock.patch.object(SL, "run_info", REAL_RUN_INFO), \
                mock.patch.object(SL, "gh_api", return_value=(0, tsv, "")):
            self.assertIsInstance(SL.run_info({"run_id": 5}), list)
            self.assertEqual(SL.main_ci_why(B), "")
            self.put(stack("g1", base="c" * 40, expected_main=B, landed=[7, 8]))      # produced B, fully landed
            self.assertEqual(SL.main_ci_why(B), "")

    def test_a_stack_built_on_the_base_is_no_proof_unless_landed_and_green_at_its_own_tip(self):
        self.put(stack("g1", base=B, landed=[]))
        self.assertEqual(SL.main_ci_why(B), NONE)
        self.put(stack("g1", base=B, landed=[7]))
        for run in (RED, ["completed", "success", "f" * 40, ""], ["in_progress", "", "", ""]):
            with mock.patch.object(SL, "run_info", return_value=run):
                self.assertEqual(SL.main_ci_why(B), NONE, run)

    def test_land_partial_of_a_red_stack_on_a_verified_base_proceeds_to_attribution(self):
        self.put(stack("v1", proves=[B]))
        red = stack("r1", base=B, rerun=True)
        self.put(red)
        plan = ("every member is a culprit", [7], [], {}, [])
        with mock.patch.object(SL, "untested_since", return_value=""), mock.patch.object(SL, "save"), \
                mock.patch.object(SL, "refuse_partial_landed"), \
                mock.patch.object(SL, "run_info", side_effect=lambda s: GREEN if s["id"] == "v1" else RED), \
                mock.patch.object(SL, "attribute_red_stack", return_value=plan) as attribute:
            with self.assertRaises(SystemExit):
                SL.cmd_land_partial("r1")
        attribute.assert_called_once()

    def test_a_base_that_can_never_be_proven_is_refused_once_by_name_and_retired(self):
        red, saved = stack("r1", base=B, rerun=True, branch="stack/r1"), []
        with mock.patch.object(SL, "run_info", return_value=RED), \
                mock.patch.object(SL, "save", side_effect=lambda st: saved.append(dict(st))):
            with self.assertRaises(SystemExit):
                SL.split_gate(red, lambda why: SL.refuse_partial(red, why))
        self.assertEqual(saved[-1]["partial_verdict"]["verdict"], "refused")
        self.assertFalse(SL.partial_pending(saved[-1], ("completed", "failure")))   # nothing left to retry
        self.assertIn(f"base {B[:9]} can never be proven green", saved[-1]["partial_verdict"]["why"])
        self.assertIn("rebuild on current main", saved[-1]["partial_verdict"]["why"])
        with mock.patch.object(SL, "retire_stack", return_value=[]) as retire:
            SL.retire_if_concluded(saved[-1], "completed", "failure")
        self.assertIn(f"base {B[:9]} can never be proven green", retire.call_args.args[2])
        self.assertNotIn("run concluded", retire.call_args.args[2])

    def test_a_transient_base_reason_records_no_verdict(self):
        for why in (SL.MainWhy(f"cannot read the ci.yml runs at base {B[:9]}: x"),
                    SL.MainWhy(f"{NONE} (latest is in_progress)"),
                    SL.MainWhy(f"main red at {B[:9]} (latest ci.yml run: failure)"), str(NONE)):
            red, saved = stack("r1", base=B, rerun=True), []
            with mock.patch.object(SL, "run_info", return_value=RED), \
                    mock.patch.object(SL, "main_ci_why", return_value=why), \
                    mock.patch.object(SL, "save", side_effect=saved.append):
                with self.assertRaises(SystemExit):
                    SL.split_gate(red, lambda w: SL.refuse_partial(red, w))
            self.assertEqual(saved, [], why)


if __name__ == "__main__":
    unittest.main()
