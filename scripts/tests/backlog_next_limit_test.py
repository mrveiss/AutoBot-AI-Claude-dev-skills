"""backlog-next (#88): the open-issue read is a full set or a loud exit, never a silently truncated one."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parents[1] / "backlog-next.py")
loader = importlib.machinery.SourceFileLoader("backlog_next_under_test", PATH)
BN = importlib.util.module_from_spec(importlib.util.spec_from_loader("backlog_next_under_test", loader))
loader.exec_module(BN)


def issues(n):
    return [{"number": i, "title": "t", "body": "", "labels": [], "comments": []} for i in range(1, n + 1)]


class OpenIssues(unittest.TestCase):
    def read(self, have, ceiling):
        """What open_issues does when `gh` answers like the real command: at most `ceiling` of the `have` issues."""
        fake = lambda *a: issues(min(have, int(a[a.index("--limit") + 1])))
        with mock.patch.object(BN, "gh_json", fake), mock.patch.object(BN, "ISSUE_LIMIT", ceiling):
            return BN.open_issues()

    def test_more_issues_than_the_old_fixed_limit_are_all_read(self):
        self.assertEqual(len(self.read(1907, 5000)), 1907)           # the old --limit 600 stopped at 600

    def test_a_result_that_reaches_the_ceiling_exits_loudly_instead_of_ranking_a_truncated_set(self):
        with self.assertRaises(SystemExit) as cm:
            self.read(1907, 1000)
        self.assertIn("reached its limit (1000)", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
