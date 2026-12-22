"""--dry-run writes nothing (#328): no gh/git/ledger mutation runs, no state file changes, and each step prints
`DRY-RUN: would ...`. The runner under pr-coordinator's sh_rc/sh is replaced by a recorder, so a write that slips past
the guard in stack_dry_run.py is SEEN (an assertion fails), never executed."""
import _sandbox  # noqa: F401  (state dir -> temp, before stack-land loads)
import contextlib, hashlib, importlib.machinery, importlib.util, io, json, re, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("stack_land_dry", str(SCRIPTS / "stack-land"))
SL = importlib.util.module_from_spec(importlib.util.spec_from_loader("stack_land_dry", loader))
loader.exec_module(SL)

WRITE_ARGV = re.compile(r"\b(rerun|merge|edit|push|delete|cancel|comment)\b|workflow run|-X ?(POST|PATCH|PUT|DELETE)"
                        r"|--method[ =](POST|PATCH|PUT|DELETE)| -[fF] |--input|\bledger\b.* (hold|unhold|claim|stack)\b")
LOCAL_GIT = re.compile(r"^git -C \S+ (-c \S+ )*(merge|checkout|branch|fetch|update-ref)\b")


def tree_hashes(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


def ledger_image(ledger):
    return json.dumps({"h": ledger.h, "sets": {k: sorted(v) for k, v in ledger.sets.items()}, "ttl": ledger.ttl},
                      sort_keys=True, default=str)


class Harness(unittest.TestCase):
    """A temp state dir, a fake ledger holding one stack record, and a recording gh/git runner."""
    RED_RUN = "completed\tfailure\tsha\turl\t1"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="stack-land-dry-")
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        (self.state / ".lock").write_text("", encoding="utf-8")
        self.argv = []
        self.ledger = _sandbox.fake_ledger(self, SL, files=True)
        self.ledger.h["lg:stack:s1"] = {"id": "s1", "run_id": "5"}
        self.ledger.sets["lg:stacks"] = {"s1"}
        pc = SL.pc()
        patches = [mock.patch.object(SL, "STATE", self.state), mock.patch.object(SL, "ledger_probe"),
                   mock.patch.object(pc, "run_bounded", side_effect=self.run_bounded),
                   mock.patch.object(pc.subprocess, "run", side_effect=self.sub_run),
                   mock.patch.object(SL, "observed_rows", return_value=[])]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(SL.dry().DRY.__setitem__, 0, False)

    def answer(self, cmd):
        """The recorded reply of one gh/git call: a red completed run for the run read, empty success for the rest."""
        self.argv.append([str(a) for a in cmd])
        if "gh" in cmd[:1] and any("actions/runs/" in str(a) for a in cmd) and "/jobs" not in " ".join(map(str, cmd)):
            return 0, self.RED_RUN, ""
        return 0, "", ""

    def run_bounded(self, cmd, timeout):
        return self.answer(cmd)

    def sub_run(self, cmd, **kw):
        rc, out, err = self.answer(cmd)
        return subprocess.CompletedProcess(cmd, rc, out, err)

    def stack(self, **kw):
        st = {"id": "s1", "run_id": 5, "landed": [], "created": SL.datetime.datetime.now().isoformat(),
              "base": "b" * 40, "tip": "t" * 40, "branch": "stack/s1",
              "prs": [{"pr": 7, "head": "h7", "merge_sha": "m7", "tree": "t7"}], **kw}
        (self.state / "s1.json").write_text(json.dumps(st), encoding="utf-8")

    def drive(self, *args):
        """main() with `args`; (exit code, stdout). Nothing may change under the state dir or in the ledger."""
        before, ledger_before = tree_hashes(self.state), ledger_image(self.ledger)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = self.dispatch(args)
        self.assertEqual(tree_hashes(self.state), before, "a state file changed under --dry-run")
        self.assertEqual(ledger_image(self.ledger), ledger_before, "the ledger changed under --dry-run")
        return rc, out.getvalue()

    def dispatch(self, args):
        ap = SL.build_parser()
        try:
            return SL.dispatch(ap, ap.parse_args(list(args)))
        except SystemExit as e:
            return e.code

    def writes(self):
        """Every recorded argv that is a remote write (local scratch git work is not one)."""
        return [" ".join(a) for a in self.argv if WRITE_ARGV.search(" ".join(a)) and not LOCAL_GIT.match(" ".join(a))]


class DryRunLand(Harness):
    def test_a_partial_land_of_a_red_stack_not_yet_rerun_reruns_nothing_and_saves_nothing(self):
        self.stack()
        rc, out = self.drive("--land", "s1", "--partial", "--dry-run")
        self.assertEqual(self.writes(), [])
        self.assertIn("DRY-RUN: would gh run rerun 5 --failed", out)
        self.assertIn("DRY-RUN: would write s1.json", out)
        self.assertEqual(rc, 2)
        self.assertTrue(any(a[:3] == ["gh", "api", "repos/mrveiss/AutoBot-AI/actions/runs/5"] or "actions/runs/5" in " ".join(a)
                            for a in self.argv), "the run was still READ under --dry-run")

    def test_a_run_read_makes_no_base_defect_observation_under_dry_run(self):
        self.stack(tip="t" * 40, prs=[{"pr": 7, "head": "h7"}])
        _, out = self.drive("--land", "s1", "--partial", "--dry-run")
        self.assertIn("DRY-RUN: would record the base-defect observation of s1", out)
        self.assertEqual([p.name for p in self.state.glob(".base-obs-*")], [])

    def test_the_probe_rerun_of_a_red_probe_reruns_nothing_and_saves_nothing(self):
        self.stack(bisect={"green": 0, "red": 1, "failing": {"1": ["job"]},
                           "probes": {"1": {"run_id": 9, "branch": "probe/s1-1"}}})
        rc, out = self.drive("--split", "s1", "--dry-run")
        self.assertEqual(self.writes(), [])
        self.assertIn("DRY-RUN: would gh run rerun 9 --failed", out)
        self.assertEqual(rc, 2)

    def test_the_same_land_without_dry_run_does_rerun(self):
        self.stack()
        with mock.patch.object(SL, "time", mock.Mock(sleep=lambda s: None, monotonic=SL.time.monotonic)):
            self.drive_real("--land", "s1", "--partial")
        self.assertTrue(any("rerun" in w for w in self.writes()), "the instrument cannot see a rerun")

    def drive_real(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.dispatch(args)


class DryRunBuild(Harness):
    def test_a_dry_run_build_pushes_dispatches_labels_and_records_nothing(self):
        facts = {"headRefName": "pr-7", "isCrossRepository": False, "headRefOid": "h7"}
        merged = [{"pr": 7, "head": "h7", "merge_sha": "m7" * 10, "tree": "t7" * 10}]
        patches = dict(pr_facts=mock.Mock(return_value=facts), check_pr=mock.Mock(return_value=[]),
                       behind_by=mock.Mock(return_value=0), pr_files=mock.Mock(return_value=[]),
                       inflight_overlap=mock.Mock(return_value=""), ensure_scratch=mock.Mock(),
                       sync_members=mock.Mock(side_effect=list), fetch_heads=mock.Mock(),
                       merge_dropping_conflicts=mock.Mock(return_value=(merged, [(7, "h7")])),
                       refuse_identical_red=mock.Mock(), ejections_state=mock.Mock(return_value={}),
                       stack_ours=mock.Mock(return_value=False), new_id=mock.Mock(return_value="s9"),
                       untested_since=mock.Mock(return_value=""))
        with mock.patch.multiple(SL, **patches):
            rc, out = self.drive("--build", "--dry-run", "--no-precheck-targeted", "t", "7")
        self.assertEqual((rc, self.writes()), (0, []))
        self.assertIn("DRY-RUN: would push", out)
        self.assertIn("DRY-RUN: would ensure", out)
        self.assertFalse((self.state / "s9.json").exists())


class WriteGuard(unittest.TestCase):
    """The classifier and the wrapper are the single choke point: pin both, and pin that no call bypasses them."""
    WRITES = [("gh", "run", "rerun", "5"), ("gh", "pr", "merge", "7"), ("gh", "pr", "edit", "7"), ("gh", "pr", "comment", "7"),
              ("gh", "workflow", "run", "x.yml"), ("gh", "label", "create", "l"), ("gh", "issue", "comment", "1"),
              ("gh", "api", "-X", "PUT", "repos/o/r/pulls/7/update-branch"), ("gh", "api", "--method=DELETE", "x"),
              ("gh", "api", "-XPOST", "x"), ("gh", "api", "x", "-f", "a=b"),
              ("git", "-C", "/s", "-c", "a=b", "push", "origin", "x"), ("/x/ledger", "--as", "pr-coordinator", "unhold", "ci-slot:7"),
              ("ledger", "stack", "set", "s1", "{}"), ("ledger", "hold", "pr:7")]
    READS = [("gh", "api", "repos/o/r/actions/runs/5"), ("gh", "api", "-X", "GET", "x"), ("gh", "pr", "view", "7"),
             ("gh", "run", "view", "5"), ("git", "-C", "/s", "fetch", "origin"), ("git", "-C", "/s", "merge", "x"),
             ("git", "-C", "/s", "ls-remote", "--heads", "origin"), ("ledger", "stacks", "--json"),
             ("/x/pr-coordinator", "--findings-gate", "7")]

    def test_every_write_argv_is_classified_and_no_read_is(self):
        D = SL.dry()
        for argv in self.WRITES:
            self.assertTrue(D.write_verb(argv), argv)
        for argv in self.READS:
            self.assertEqual(D.write_verb(argv), "", argv)

    def test_under_dry_run_the_wrapper_never_calls_the_runner_for_a_write_and_always_for_a_read(self):
        D, calls = SL.dry(), []
        wrapped = D.guarded_run(lambda *c, **k: calls.append(c) or (0, "real", ""), (0, "", ""))
        self.addCleanup(D.DRY.__setitem__, 0, False)
        D.DRY[0] = True
        with contextlib.redirect_stdout(io.StringIO()) as out:
            for argv in self.WRITES:
                self.assertEqual(wrapped(*argv), (0, "", ""))
            self.assertEqual(wrapped("gh", "pr", "view", "7"), (0, "real", ""))
        self.assertEqual(calls, [("gh", "pr", "view", "7")])
        self.assertEqual(out.getvalue().count("DRY-RUN: would "), len(self.WRITES))
        D.DRY[0] = False
        wrapped("gh", "run", "rerun", "5")
        self.assertEqual(calls[-1], ("gh", "run", "rerun", "5"))

    def test_the_primitives_stack_land_writes_through_are_armed(self):
        pc = SL.pc()
        for name in ("sh_rc", "sh", "write_atomic"):
            self.assertTrue(hasattr(getattr(pc, name), "unguarded"), name)

    def test_no_gh_or_git_write_bypasses_the_guarded_primitives(self):
        """A subprocess call in stack-land or pr-coordinator that spells a write verb is a bypass of the wrapper."""
        spelled = re.compile(r"subprocess\.(run|Popen|call|check_output|check_call)\(\s*\[?\s*[\"'](gh|git)[\"'][^\n]*"
                             r"[\"'](push|rerun|merge|edit|comment|delete|cancel|create)[\"']")
        for name in ("stack-land", "pr-coordinator"):
            for n, line in enumerate((SCRIPTS / name).read_text(encoding="utf-8").splitlines(), 1):
                self.assertIsNone(spelled.search(line), f"{name}:{n} writes outside the dry-run guard: {line.strip()}")


if __name__ == "__main__":
    unittest.main()
