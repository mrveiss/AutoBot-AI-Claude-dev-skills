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
B, TIP, PARTIAL = "b" * 40, "t" * 40, "p" * 40
GREEN, RED = ("completed", "success", TIP, ""), ("completed", "failure", "", "")
NONE = f"no completed ci.yml run at base {B[:9]}"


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
        SL.clear_untested(verifier)
        self.assertEqual(verifier["proves"], sorted([B, PARTIAL]))
        self.assertEqual(json.loads((self.d / "v1.json").read_text(encoding="utf-8"))["proves"], verifier["proves"])
        self.assertEqual(SL.untested_since(), "")

    def test_main_ci_why_accepts_the_recorded_proof_of_a_verifying_stack(self):
        self.put(stack("v1", proves=[B, PARTIAL]))
        for sha in (B, PARTIAL):
            self.assertEqual(SL.main_ci_why(sha), "")
        self.assertNotEqual(SL.main_ci_why("c" * 40), "")

    def test_main_ci_why_accepts_a_landed_green_stack_built_on_the_base(self):
        self.put(stack("g1", base=B, landed=[7]))
        self.assertEqual(SL.main_ci_why(B), "")

    def test_a_stack_built_on_the_base_is_no_proof_unless_landed_and_green_at_its_own_tip(self):
        self.put(stack("g1", base=B, landed=[]))
        self.assertEqual(SL.main_ci_why(B), NONE)
        self.put(stack("g1", base=B, landed=[7]))
        for run in (RED, ("completed", "success", "f" * 40, ""), ("in_progress", "", "", "")):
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
        red, saved = stack("r1", base=B, rerun=True), []
        with mock.patch.object(SL, "run_info", return_value=RED), \
                mock.patch.object(SL, "save", side_effect=saved.append):
            with self.assertRaises(SystemExit):
                SL.split_gate(red, lambda why: SL.refuse_partial(red, why))
        self.assertEqual(saved[-1]["partial_verdict"]["verdict"], "refused")
        self.assertFalse(SL.partial_pending(saved[-1], ("completed", "failure")))   # nothing left to retry
        self.assertIn(f"base {B[:9]} can never be proven green", saved[-1]["partial_verdict"]["why"])

    def test_a_transient_base_reason_records_no_verdict(self):
        for why in (f"cannot read the ci.yml runs at base {B[:9]}: x", f"{NONE} (latest is in_progress)",
                    f"main red at {B[:9]} (latest ci.yml run: failure)"):
            red, saved = stack("r1", base=B, rerun=True), []
            with mock.patch.object(SL, "run_info", return_value=RED), \
                    mock.patch.object(SL, "main_ci_why", return_value=why), \
                    mock.patch.object(SL, "save", side_effect=saved.append):
                with self.assertRaises(SystemExit):
                    SL.split_gate(red, lambda w: SL.refuse_partial(red, w))
            self.assertEqual(saved, [], why)


if __name__ == "__main__":
    unittest.main()
