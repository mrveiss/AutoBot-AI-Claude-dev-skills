"""#258: the pre-check's api-wiring audit is the step body of the checkout's own _gate-api-wiring.yml, read at run time
(no copy to drift). Real bash and awk; `python` and `$SLM_PY` are logging stubs."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, subprocess, tempfile, unittest
from pathlib import Path

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_aw", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_aw", loader))
loader.exec_module(SL)

WORKFLOW = """name: API Wiring Audit (reusable body)
on:
  workflow_call:
    inputs:
      runner:
        type: string
jobs:
  audit:
    name: API Wiring Audit
    steps:
      - uses: actions/checkout@v7
      - name: Install SLM backend dependencies (best-effort)
        run: |
          echo NOT-THE-AUDIT
      - name: Run API wiring audit
        run: |
          set -o pipefail
          export PYTHONPATH="$PWD:${PYTHONPATH:-}"
          if python scripts/audit_api_wiring.py --dump-openapi openapi.json; then
            if python scripts/audit_api_wiring.py --dump-slm-openapi slm_openapi.json; then
              SLM_ARGS=(--slm-openapi slm_openapi.json)
            fi

            python scripts/audit_api_wiring.py --openapi openapi.json "${SLM_ARGS[@]}" --fail-on-unwired
          else
            python scripts/audit_api_wiring.py
          fi
      - name: Record that every step passed
        run: echo ok=true
"""


class AuditFromWorkflow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        (self.d / ".github/workflows").mkdir(parents=True)
        (self.d / SL.AUDIT_WORKFLOW).write_text(WORKFLOW, encoding="utf-8")
        for name, rc in (("python", 0), ("slm_python", 0)):
            f = self.d / name
            body = f'#!/bin/sh\necho "{name} $*" >> "{self.d}/calls"\nexit ${{FAIL_{name}:-{rc}}}\n'
            f.write_text(body, encoding="utf-8")
            f.chmod(0o755)

    def run_audit(self, env=""):
        script = (f'W={self.d}/w; cd {self.d}; export PATH={self.d}:$PATH SLM_PY={self.d}/slm_python {env}\n'
                  + SL.audit_extract_script() + SL.audit_run_script() + '\necho "A=$A"\n')
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        calls = (self.d / "calls").read_text(encoding="utf-8").splitlines() if (self.d / "calls").exists() else []
        return r, calls

    def test_the_body_is_read_from_the_workflow_not_copied(self):
        self.assertFalse(hasattr(SL, "AUDIT_STEP"))
        r, calls = self.run_audit()
        self.assertIn("A=0", r.stdout)
        self.assertNotIn("NOT-THE-AUDIT", (self.d / "w.audit.log").read_text(encoding="utf-8"))
        self.assertEqual(calls[0], "python scripts/audit_api_wiring.py --dump-openapi openapi.json")
        self.assertEqual(calls[-1], "python scripts/audit_api_wiring.py --openapi openapi.json "
                                    "--slm-openapi slm_openapi.json --fail-on-unwired")

    def test_a_changed_workflow_changes_what_runs(self):
        (self.d / SL.AUDIT_WORKFLOW).write_text(WORKFLOW.replace("--fail-on-unwired", "--fail-on-unwired --new-flag"),
                                                encoding="utf-8")
        self.assertIn("--new-flag", self.run_audit()[1][-1])

    def test_only_the_slm_dump_runs_on_the_slm_interpreter(self):
        calls = self.run_audit()[1]
        self.assertEqual([c.split()[0] for c in calls], ["python", "slm_python", "python"])
        self.assertIn("--dump-slm-openapi", calls[1])

    def test_a_failing_audit_is_the_exit_status_as_in_ci(self):
        r, _ = self.run_audit("FAIL_python=1")
        self.assertIn("A=1", r.stdout)

    def test_a_workflow_without_the_step_is_a_setup_failure_never_a_pass(self):
        (self.d / SL.AUDIT_WORKFLOW).write_text(WORKFLOW.replace("Run API wiring audit", "Renamed"), encoding="utf-8")
        r, calls = self.run_audit()
        self.assertEqual(r.returncode, 3)
        self.assertIn("@@SETUP no run body for step 'Run API wiring audit'", r.stdout)
        self.assertEqual(calls, [])

    def test_a_list_item_line_inside_the_run_body_does_not_end_the_extraction(self):
        text = WORKFLOW.replace('          if python scripts/audit_api_wiring.py --dump-openapi',
                                '          - not-a-step: a list item written inside the body\n'
                                '          if python scripts/audit_api_wiring.py --dump-openapi')
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        wf = d / "wf.yml"
        wf.write_text(text, encoding="utf-8")
        out = subprocess.run(["awk", "-v", "job=audit", "-v", "step=Run API wiring audit", SL.STEP_BODY_AWK, str(wf)],
                             capture_output=True, text=True).stdout
        self.assertIn("- not-a-step: a list item written inside the body", out)
        self.assertIn("--fail-on-unwired", out)
        self.assertNotIn("Record that every step passed", out)

    def test_the_run_script_carries_no_copy_of_the_audit(self):
        text = SL.precheck_run_script(1, "")
        self.assertNotIn("audit_api_wiring.py", text)


if __name__ == "__main__":
    unittest.main()
