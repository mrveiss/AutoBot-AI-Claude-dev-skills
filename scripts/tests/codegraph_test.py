"""codegraph (dev-skills #168): impact, ambiguous, not-indexed, stale, against a fake HTTP server."""
import json, os, subprocess, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SCRIPT = Path(__file__).resolve().parents[1] / "codegraph"
OLD, NEW = "a" * 40, "b" * 40
SEEN = []
ANSWERS = {}


def provenance(commit, expected):
    stale = None if not expected else not commit.startswith(expected[:12])
    fresh = "unchecked" if not expected else "stale" if stale else "current"
    return {"source_scope": "cross-source", "indexed_at_commit": commit, "indexed_at": "t", "index_root": "r",
            "freshness": fresh, "stale": stale, "expected_commit": expected}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        SEEN.append((url.path, q, self.headers.get("Authorization")))
        body = ANSWERS[url.path](q)
        data = json.dumps(body).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)


def impact(commit=OLD):
    def answer(q):
        exp = q.get("expected_commit")
        if q["symbol"] == "dup":
            return {"indexed": True, "status": "ambiguous", "symbol": "dup", "candidate_count": 2, "truncated": False,
                    "candidates": [{"node_id": "a.dup", "kind": "function", "path": "a.py", "line": 1},
                                   {"node_id": "b.dup", "kind": "function", "path": "b.py", "line": 2}],
                    "impact": None, **provenance(commit, exp)}
        if q["symbol"] == "nope" or q["symbol"].startswith("__codegraph"):
            return {"indexed": True, "status": "not_found", "symbol": q["symbol"], "impact": None,
                    **provenance(commit, exp)}
        return {"indexed": True, "root_id": "m.f", "seed_ids": ["m.f"], "reached": ["m.f", "m.g", "n.h"],
                "edges": [{}], "skipped_edges": [], "resolved_edge_count": 1, "unresolved_edge_count": 0,
                "max_depth": int(q.get("max_depth", 5)), "depth_reached": 2, "depth_capped": False,
                "depth_capped_frontier": [], **provenance(commit, exp)}
    return answer


class CodegraphTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        SEEN.clear()
        ANSWERS.clear()
        ANSWERS["/api/analytics/codebase/impact"] = impact()

    def run_cg(self, *args, env=None, commit=OLD):
        e = {k: v for k, v in os.environ.items() if not k.startswith("AUTOBOT_")}
        e.update({"AUTOBOT_BACKEND_URL": f"http://127.0.0.1:{self.srv.server_port}", "AUTOBOT_TOKEN": "tok",
                  "AUTOBOT_CODE_SOURCE_ID": "src1", **(env or {})})
        return subprocess.run([str(SCRIPT), "--commit", commit, *args], capture_output=True, text=True, env=e)

    def test_impact_lists_callers_with_commit_and_auth(self):
        r = self.run_cg("impact", "f")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"indexed_at_commit: {OLD}", r.stdout)
        self.assertIn("freshness: CURRENT", r.stdout)
        self.assertIn("affected: 2", r.stdout)
        self.assertIn("m.g", r.stdout)
        path, q, auth = SEEN[0]
        self.assertEqual((q["symbol"], q["expected_commit"], auth), ("f", OLD, "Bearer tok"))

    def test_callers_is_depth_one(self):
        r = self.run_cg("callers", "f")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(SEEN[0][1]["max_depth"], "1")

    def test_ambiguous_is_reported_not_empty(self):
        r = self.run_cg("impact", "dup")
        self.assertEqual(r.returncode, 3)
        self.assertIn("AMBIGUOUS", r.stdout)
        self.assertIn("b.dup", r.stdout)

    def test_not_found_is_distinct(self):
        r = self.run_cg("impact", "nope")
        self.assertEqual(r.returncode, 5)
        self.assertIn("NOT FOUND", r.stdout)

    def test_not_indexed_is_reported_not_zero_callers(self):
        ANSWERS["/api/analytics/codebase/impact"] = lambda q: {
            "indexed": False, "source_scope": "cross-source", "message": "graph not built",
            "indexed_at_commit": None, "freshness": "unknown", "stale": None}
        r = self.run_cg("impact", "f")
        self.assertEqual(r.returncode, 4)
        self.assertIn("NOT INDEXED", r.stdout)
        self.assertNotIn("affected: 0", r.stdout)

    def test_stale_is_flagged_and_fail_stale_exits_6(self):
        ANSWERS["/api/analytics/codebase/impact"] = impact(commit=NEW)
        r = self.run_cg("--fail-stale", "impact", "f")
        self.assertEqual(r.returncode, 6)
        self.assertIn("freshness: STALE", r.stdout)

    def test_decl_filters_by_name_and_reports_commit(self):
        ANSWERS["/api/analytics/codebase/declarations"] = lambda q: {
            "total_count": 2, "declarations": [
                {"name": "f", "type": "function", "file_path": "m.py", "line_number": 3},
                {"name": "g", "type": "function", "file_path": "m.py", "line_number": 9}]}
        r = self.run_cg("decl", "f")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("function f  m.py:3", r.stdout)
        self.assertNotIn("m.py:9", r.stdout)
        self.assertIn(f"indexed_at_commit: {OLD}", r.stdout)
        self.assertEqual(SEEN[0][1]["source_id"], "src1")

    def test_imports_live_walk_is_not_indexed(self):
        ANSWERS["/api/analytics/codebase/analytics/import-tree"] = lambda q: {
            "storage_type": "live_walk", "import_tree": []}
        r = self.run_cg("imports", "m")
        self.assertEqual(r.returncode, 4)
        self.assertIn("NOT INDEXED", r.stdout)

    def test_status_prints_job_and_commit(self):
        ANSWERS["/api/analytics/codebase/index/current"] = lambda q: {"has_active_job": False, "status": "idle"}
        r = self.run_cg("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("index job: idle", r.stdout)
        self.assertIn(f"indexed_at_commit: {OLD}", r.stdout)

    def test_missing_config_is_named(self):
        r = self.run_cg("decl", "f", env={"AUTOBOT_CODE_SOURCE_ID": ""})
        self.assertEqual(r.returncode, 2)
        self.assertIn("AUTOBOT_CODE_SOURCE_ID", r.stderr)
        r = self.run_cg("impact", "f", env={"AUTOBOT_BACKEND_URL": ""})
        self.assertIn("AUTOBOT_BACKEND_URL", r.stderr)


if __name__ == "__main__":
    unittest.main()
