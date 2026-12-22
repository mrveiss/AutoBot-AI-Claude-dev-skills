"""ix _keys (#313): the FT.SEARCH reply is read the same in RESP2 (flat list) and RESP3 (map with `results`), so
`ix ls` / `ix find` work on either client protocol. A fake client stands in for Redis; no live index."""
import argparse, contextlib, importlib.machinery, importlib.util, io, sys, types, unittest
from pathlib import Path

if "redis" not in sys.modules:
    try:
        import redis  # noqa: F401
    except ImportError:
        sys.modules["redis"] = types.SimpleNamespace(Redis=object)

PATH = str(Path(__file__).resolve().parents[1] / "ix")
loader = importlib.machinery.SourceFileLoader("ix_under_test", PATH)
IX = importlib.util.module_from_spec(importlib.util.spec_from_loader("ix_under_test", loader))
loader.exec_module(IX)

K1, K2 = IX.PREFIX + "aaa", IX.PREFIX + "bbb"
RESP2 = [2, K1, K2]
RESP3 = {"attributes": [], "total_results": 2, "format": "STRING", "warning": [],
         "results": [{"id": K1, "extra_attributes": {}, "values": []}, {"id": K2, "extra_attributes": {}, "values": []}]}
DOC = {"id": "aaa", "ts": 0, "exit": 0, "lines": 3, "cmd": "echo hi", "digest": "hi"}


class FakeJson:
    def mget(self, keys, path): return [[DOC] for _ in keys]


class FakeClient:
    def __init__(self, reply): self.reply = reply
    def execute_command(self, *a): return self.reply
    def json(self): return FakeJson()


class KeysTest(unittest.TestCase):
    def test_resp2_and_resp3_replies_give_the_same_keys(self):
        self.assertEqual(IX._keys(RESP2), [K1, K2])
        self.assertEqual(IX._keys(RESP3), [K1, K2])

    def test_undecoded_bytes_in_either_shape(self):
        self.assertEqual(IX._keys([2, K1.encode(), K2.encode()]), [K1, K2])
        self.assertEqual(IX._keys({b"results": [{b"id": K1.encode()}]}), [K1])

    def test_an_empty_or_foreign_reply_yields_no_keys(self):
        self.assertEqual(IX._keys([0]), [])
        self.assertEqual(IX._keys({"total_results": 0, "results": []}), [])
        self.assertEqual(IX._keys([1, "other:key"]), [])

    def test_ix_ls_works_on_a_resp3_reply(self):
        out = io.StringIO()
        IX.client = lambda: FakeClient(RESP3)
        with contextlib.redirect_stdout(out):
            rc = IX.cmd_ls(argparse.Namespace(tag=[], n=10))
        self.assertEqual(rc, 0)
        self.assertIn("2 shown", out.getvalue())


if __name__ == "__main__":
    unittest.main()
