"""ci-gate must read every check-run page: a head with >100 check-runs had its page-2 required contexts ignored (WAIT forever)."""
import stat, subprocess, tempfile, unittest
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "ci-gate"
SHA = "b" * 40
LATE = ["No commit trailers", "No open blocks-merge issues reference this PR"]
EXTRA = "python-suite"   # ci-gate always consults it


def stub(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class CiGatePaginate(unittest.TestCase):
    def verdict(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        b, s = tmp / "bin", tmp / ".claude" / "scripts"
        b.mkdir(), s.mkdir(parents=True)
        rows = [(i, f"filler-{i}") for i in range(1, 101)] + [(200 + i, n) for i, n in enumerate(LATE + [EXTRA])]
        data = tmp / "runs.tsv"   # first 100 rows are page 1; the two required contexts are page 2
        data.write_text("".join(f"{i}\t{n}\tcompleted\tsuccess\n" for i, n in rows), encoding="utf-8")
        stub(b / "gh", f'''case "$*" in
  *required_status_checks*) printf '%s\\n' "{LATE[0]}" "{LATE[1]}";;
  "pr view"*headRefOid*) echo '{{"headRefOid":"{SHA}","state":"OPEN","isDraft":false}}';;
  "pr view"*mergeable*) echo MERGEABLE;;
  *check-runs*) if [[ "$*" == *--paginate* ]]; then cat {data}; else head -100 {data}; fi;;
  *) exit 0;;
esac
''')
        stub(b / "redis-cli", "exit 0")
        stub(s / "behind-ok", "exit 0")
        env = {"PATH": f"{b}:/usr/bin:/bin", "HOME": str(tmp)}
        out = subprocess.run(["bash", str(GATE), "7"], env=env, capture_output=True, text=True, encoding="utf-8")
        return out.stdout

    def test_required_contexts_on_page_two_are_read(self):
        v = self.verdict()
        self.assertIn("GREEN", v, v)
        self.assertNotIn("WAIT", v)


class StackCiFilter(unittest.TestCase):
    """#348: stack-land's informational `stack-ci` status is dropped by ci-gate's and pr-watch's own jq filters."""
    def run_script(self, script, gh_body, *args):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        b, s = tmp / "bin", tmp / ".claude" / "scripts"
        b.mkdir(), s.mkdir(parents=True)
        stub(b / "gh", gh_body)
        stub(b / "redis-cli", "exit 0")
        stub(b / "sleep", "exit 0")
        env = {"PATH": f"{b}:/usr/bin:/bin", "HOME": str(tmp)}
        return subprocess.run(["bash", str(GATE.parent / script), *args], env=env, capture_output=True, text=True,
                              encoding="utf-8", timeout=60).stdout

    def test_a_pending_stack_ci_is_not_an_unfinished_run_to_ci_gate(self):
        """All-skipped python-suite waits while anything is unfinished: stack-ci must not count."""
        out = self.run_script("ci-gate", f'''filter=""; prev=""
for a in "$@"; do [ "$prev" = -q ] && filter="$a"; prev="$a"; done
case "$*" in
  *required_status_checks*) printf '%s\\n' "{LATE[0]}";;
  "pr view"*headRefOid*) echo '{{"headRefOid":"{SHA}","state":"OPEN","isDraft":false}}';;
  *check-runs*) printf '1\\t{LATE[0]}\\tcompleted\\tsuccess\\n2\\t{EXTRA}\\tcompleted\\tskipped\\n';;
  */status?*) echo '{{"statuses":[{{"context":"stack-ci","state":"pending"}}]}}' | jq -r "$filter";;
  *) exit 0;;
esac
''', "7")
        self.assertIn(f"RED {EXTRA}(all-skipped", out)
        self.assertNotIn("WAIT", out)

    def test_a_stack_ci_status_is_not_a_check_to_pr_watch(self):
        for state in ("PENDING", "FAILURE"):
            out = self.run_script("pr-watch", f'''echo '{{"statusCheckRollup":[
 {{"name":"lint","status":"COMPLETED","conclusion":"SUCCESS"}},{{"context":"stack-ci","state":"{state}"}}]}}'
''', "7", "1", "2", "1")
            self.assertIn("ALL REPORTED, GREEN (1 checks, 1 success)", out, state)


if __name__ == "__main__":
    unittest.main()
