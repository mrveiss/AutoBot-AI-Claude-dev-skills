"""#205: the pre-check starts throwaway containers for the `services:` of the checkout's own ci.yml, read at run time
(image, version, env, health options), exports the host port the way CI's own step does, and removes the containers
when the run ends; a host without a container runtime is a SETUP verdict. Real bash, a fake docker, real PyYAML."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import importlib.machinery, importlib.util, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "stack-land")
loader = importlib.machinery.SourceFileLoader("stack_land_svc", PATH)
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_svc", loader))
loader.exec_module(SL)

CI = """name: CI
jobs:
  python-shard:
    services:
      redis:
        image: registry.example/ci-redis:7-alpine
        credentials:
          username: ${{ github.actor }}
          password: ${{ secrets.GITHUB_TOKEN }}
        env:
          REDIS_MODE: standalone
          REDIS_PASS: ${{ secrets.X }}
        ports:
          - ${{ matrix.pool && '6379' || '6379:6379' }}
        options: >-
          --health-cmd "redis-cli ping"
          --health-interval 5s
          --health-retries 10
    steps:
    - uses: actions/checkout@v7
    - name: Point the suite at the service container's Redis port (self-hosted)
      if: runner.environment == 'self-hosted'
      shell: bash
      env:
        REDIS_HOST_PORT: ${{ job.services.redis.ports['6379'] }}
      run: |
        test -n "$REDIS_HOST_PORT" || { echo "::error::no host port"; exit 1; }
        echo "AUTOBOT_REDIS_PORT=${REDIS_HOST_PORT}" >> "$GITHUB_ENV"
    - name: Verify the suite resolves the exported Redis port (self-hosted)
      if: runner.environment == 'self-hosted'
      env:
        REDIS_HOST_PORT: ${{ job.services.redis.ports['6379'] }}
      run: |
        python3 -c "import this"
  short-check:
    steps:
    - run: echo no services here
"""
FAKE_DOCKER = r'''#!/bin/bash
echo "$*" >> "$DK/calls"
case "$1" in
  info) [ -z "${NO_DAEMON:-}" ];;
  ps) f="${@: -1}"; f="${f#label=}"
      for n in $(cat "$DK/ids" 2>/dev/null); do grep -qF -- "$f" "$DK/run-$n" && echo "$n"; done; exit 0;;
  run) shift; while [ $# -gt 0 ]; do [ "$1" = --name ] && n="$2"; shift; done; echo "$n" >> "$DK/ids"
       echo "$ORIG" > "$DK/run-$n";;
  inspect) case "$*" in *Health*) echo "${HEALTH:-healthy}";; *) echo "${AT:-$(date +%s)}";; esac;;
  port) echo "127.0.0.1:${HOSTPORT:-49153}"; echo "[::]:${HOSTPORT:-49153}";;
  rm) n="${@: -1}"; grep -vxF "$n" "$DK/ids" > "$DK/ids.new"; mv "$DK/ids.new" "$DK/ids";;
esac
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        self.bin, self.dk, self.w = self.tmp / "bin", self.tmp / "dk", self.tmp / "work" / "t1"
        for d in (self.bin, self.dk, self.w / ".github/workflows"):
            d.mkdir(parents=True)
        (self.bin / "python").symlink_to(sys.executable)
        self.workflow(CI)
        self.docker(FAKE_DOCKER)

    def workflow(self, text):
        (self.w / SL.SERVICES_WORKFLOW).write_text(text, encoding="utf-8")

    def docker(self, body):
        # `run` records the full argument list so a test reads what the workflow asked for
        body = body.replace('echo "$ORIG" > "$DK/run-$n"', 'echo "$ORIG_ARGS" > "$DK/run-$n"')
        f = self.bin / "docker"
        f.write_text(body.replace('echo "$*" >> "$DK/calls"', 'echo "$*" >> "$DK/calls"; ORIG_ARGS="$*"'),
                     encoding="utf-8")
        f.chmod(0o755)

    def run_script(self, script, env=None, path=None):
        pre = f'set -u; R={self.tmp}; W={self.w}; cd {self.w}\n' + SL.SVC_STUB + "trap svc_down EXIT\n"
        e = {**os.environ, "DK": str(self.dk), "PATH": path or f"{self.bin}:{os.environ['PATH']}", **(env or {})}
        return subprocess.run(["bash", "-c", pre + script + '\necho "PORT=${AUTOBOT_REDIS_PORT:-none}"\n'],
                              env=e, capture_output=True, text=True, timeout=60)

    def calls(self):
        f = self.dk / "calls"
        return f.read_text(encoding="utf-8").splitlines() if f.exists() else []

    def ids(self):
        f = self.dk / "ids"
        return f.read_text(encoding="utf-8").split() if f.exists() else []


class Services(Base):
    def test_the_container_is_started_from_the_workflows_own_definition(self):
        r = self.run_script(SL.services_script())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        run = next(c for c in self.calls() if c.startswith("run "))
        self.assertIn("registry.example/ci-redis:7-alpine", run)
        self.assertIn("-e REDIS_MODE=standalone", run)
        self.assertIn("-p 127.0.0.1::6379", run)
        for flag in ("--health-cmd redis-cli ping", "--health-interval 5s", "--health-retries 10"):
            self.assertIn(flag, run)
        self.assertNotIn("secrets", run)
        self.assertIn("@@WARN service redis env REDIS_PASS is an expression, not set", r.stdout)
        self.assertIn("@@SERVICES redis", r.stdout)

    def test_ci_own_step_exports_the_host_port_and_the_tests_see_it(self):
        r = self.run_script(SL.services_script())
        self.assertIn("PORT=49153", r.stdout)

    def test_only_the_step_that_exports_to_github_env_runs(self):
        self.run_script(SL.services_script())
        self.assertEqual(len(list((self.tmp / "work").glob("t1.svc/step-*.sh"))), 0)    # removed with the run
        self.assertFalse(any("import this" in c for c in self.calls()))

    def test_the_container_is_removed_when_the_run_ends(self):
        self.run_script(SL.services_script())
        self.assertTrue(any(c.startswith("rm -f -v") for c in self.calls()))
        self.assertEqual(self.ids(), [])
        self.assertFalse((self.tmp / "work" / "t1.svc").exists())

    def test_an_unhealthy_service_is_a_setup_verdict_and_is_still_removed(self):
        r = self.run_script(SL.services_script(), {"HEALTH": "unhealthy"})
        self.assertEqual(r.returncode, 3)
        self.assertIn("@@SETUP service-unhealthy redis", r.stdout)
        self.assertEqual(self.ids(), [])

    def test_no_container_runtime_is_a_setup_verdict(self):
        (self.bin / "docker").unlink()
        r = self.run_script(SL.services_script(), path=f"{self.bin}:/usr/bin:/bin")
        self.assertEqual(r.returncode, 3)
        self.assertIn("@@SETUP no-container-runtime", r.stdout)

    def test_a_runtime_whose_daemon_is_down_is_the_same_verdict(self):
        r = self.run_script(SL.services_script(), {"NO_DAEMON": "1"})
        self.assertEqual((r.returncode, "@@SETUP no-container-runtime" in r.stdout), (3, True))

    def test_a_ci_without_services_needs_no_runtime_and_starts_nothing(self):
        self.workflow("jobs:\n  a:\n    steps:\n    - run: echo hi\n")
        (self.bin / "docker").unlink()
        r = self.run_script(SL.services_script(), path=f"{self.bin}:/usr/bin:/bin")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("@@SERVICES", r.stdout)

    def test_an_option_that_is_not_a_health_flag_is_refused(self):
        self.workflow(CI.replace("--health-interval 5s", "--privileged -v /:/host"))
        r = self.run_script(SL.services_script())
        self.assertEqual(r.returncode, 3)
        self.assertIn("@@SETUP service-option-refused --privileged", r.stdout)
        self.assertFalse(any(c.startswith("run ") for c in self.calls()))

    def test_a_line_break_in_an_option_cannot_become_a_second_docker_argument(self):
        opts = ('options: >-\n          --health-cmd "redis-cli ping"\n          --health-interval 5s\n'
                '          --health-retries 10')
        self.workflow(CI.replace(opts, 'options: "--health-cmd=x\\n--privileged"'))     # YAML escape: a real LF
        r = self.run_script(SL.services_script())
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("@@SETUP service-definition-refused options (control character)", r.stdout)
        self.assertFalse(any(c.startswith("run ") for c in self.calls()))

    def test_a_line_break_in_an_env_value_cannot_mount_the_host(self):
        self.workflow(CI.replace("REDIS_MODE: standalone", 'REDIS_MODE: "v\\n-v /:/h"'))
        r = self.run_script(SL.services_script())
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("@@SETUP service-definition-refused redis (control character)", r.stdout)
        self.assertFalse(any(c.startswith("run ") for c in self.calls()))

    def test_a_trailing_line_break_in_the_image_is_refused(self):
        self.workflow(CI.replace("image: registry.example/ci-redis:7-alpine", 'image: "ci-redis:7\\n"'))
        r = self.run_script(SL.services_script())
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("@@SETUP service-definition-refused", r.stdout)

    def test_the_image_registry_can_be_pinned(self):
        pinned = SL.services_script().replace('REGISTRIES = [r for r in "".split(",") if r]',
                                              'REGISTRIES = [r for r in "ghcr.io".split(",") if r]')
        self.assertNotEqual(pinned, SL.services_script())
        r = self.run_script(pinned)
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("@@SETUP service-definition-refused redis", r.stdout)
        self.assertFalse(any(c.startswith("run ") for c in self.calls()))

    def test_a_docker_io_entry_means_implicit_hub_images(self):
        self.workflow(CI.replace("registry.example/ci-redis:7-alpine", "redis:7-alpine"))
        with mock.patch.object(SL, "SERVICES_REGISTRIES", "docker.io"):
            r = self.run_script(SL.services_script())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with mock.patch.object(SL, "SERVICES_REGISTRIES", "ghcr.io"):
            r = self.run_script(SL.services_script())
        self.assertEqual(r.returncode, 3, r.stdout)

    def test_the_registry_allowlist_comes_from_the_environment(self):
        with mock.patch.object(SL, "SERVICES_REGISTRIES", "registry.example"):
            r = self.run_script(SL.services_script())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_definition_script_that_crashes_is_a_named_setup_verdict(self):
        self.workflow("jobs: [not, a, mapping\n")
        r = self.run_script(SL.services_script())
        self.assertEqual(r.returncode, 3)
        self.assertIn("@@SETUP service-definition-failed", r.stdout)

    def test_ci_own_step_is_bounded_by_the_services_timeout(self):
        self.assertIn("timeout -k", SL.SERVICES_SH.split("svc_port_step()")[1].split("svc_env()")[0])

    def test_a_stale_labelled_container_is_swept_and_a_fresh_one_is_not(self):
        for name, at in (("old", int(time.time()) - SL.SERVICES_STALE_S - 100), ("new", int(time.time()))):
            (self.dk / f"run-{name}").write_text(f"--label stack-land-svc-at={at}", encoding="utf-8")
        (self.dk / "ids").write_text("old\nnew\n", encoding="utf-8")
        self.docker(FAKE_DOCKER.replace('*) echo "${AT:-$(date +%s)}"', '*) cat "$DK/at-${@: -1}"'))
        for name, at in (("old", int(time.time()) - SL.SERVICES_STALE_S - 100), ("new", int(time.time()))):
            (self.dk / f"at-{name}").write_text(str(at), encoding="utf-8")
        self.run_script(SL.services_script())
        self.assertIn("rm -f -v old", self.calls())
        self.assertNotIn("rm -f -v new", self.calls())


class Wiring(unittest.TestCase):
    def test_the_python_runs_start_services_and_the_short_check_does_not(self):
        self.assertIn("svc_up", SL.precheck_setup_script("main", "t"))
        self.assertNotIn("svc_up\n", SL.precheck_setup_script("main", "t", services=False).split("vgc")[-1])
        self.assertEqual(SL.services_script(wanted=False), "")

    def test_the_targeted_script_starts_them_only_when_a_pytest_file_is_selected(self):
        s = SL.targeted_script(7, ["a_test.py"], "t", "m" * 40, "h" * 40, fe_changed=["autobot-frontend/src/a.ts"])
        self.assertIn(f"if {SL.TARGETED_PY_COND}; then svc_up; fi", s)
        self.assertIn("svc_down; rm -rf", s)

    def test_both_traps_remove_the_containers(self):
        self.assertIn("svc_down; rm -rf", SL.precheck_setup_script("main", "t"))

    def test_the_ssh_slack_covers_the_start_and_health_waits(self):
        self.assertGreaterEqual(SL.PRECHECK_SSH_SLACK, 1800 + SL.NODE_BUILD_TIMEOUT + 2 * SL.SERVICES_TIMEOUT)
        self.assertGreaterEqual(SL.TARGETED_SSH_SLACK, 2 * SL.SERVICES_TIMEOUT)

    def test_nothing_of_ci_services_is_copied_into_stack_land(self):
        text = Path(PATH).read_text(encoding="utf-8")
        for copied in ("ci-redis", "redis-cli ping", "7-alpine", "AUTOBOT_REDIS_PORT"):
            self.assertNotIn(copied, text)


if __name__ == "__main__":
    unittest.main()
