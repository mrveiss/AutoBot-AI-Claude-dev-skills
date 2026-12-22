"""ledger addr (#301): a ledger name resolves to its SendMessage address, `uds:` + the recorded messaging socket.
A takeover alias resolves to the new name; a session with no beat or no socket exits 1 and prints no address; an idle
one prints the address and warns. Fake redis; no live ledger."""
import argparse, contextlib, importlib.machinery, importlib.util, io, sys, time, types, unittest
from pathlib import Path

try:
    import redis.exceptions  # noqa: F401
except ImportError:
    _exc = types.ModuleType("redis.exceptions"); _exc.WatchError = type("WatchError", (Exception,), {})
    sys.modules.update({"redis": types.ModuleType("redis"), "redis.exceptions": _exc})

PATH = str(Path(__file__).resolve().parents[1] / "ledger")
loader = importlib.machinery.SourceFileLoader("ledger_addr_under_test", PATH)
LG = importlib.util.module_from_spec(importlib.util.spec_from_loader("ledger_addr_under_test", loader))
loader.exec_module(LG)

SOCK = "/run/user/1000/cc-socks/4242.sock"


class FakeR:
    def __init__(self): self.h, self.kv = {}, {}
    def hgetall(self, k): return dict(self.h.get(k, {}))
    def get(self, k): return self.kv.get(k)


def session(r, name, socket=SOCK, beat_age=None):
    r.h[f"lg:session:{name}"] = {"sid": "abc", "socket": socket, "seen": str(time.time())}
    if beat_age is not None:
        r.kv[f"lg:alive:{name}"] = str(time.time() - beat_age)


def run(r, name):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = LG.cmd_addr(r, argparse.Namespace(name=name))
    return rc, out.getvalue().strip(), err.getvalue().strip()


class AddrTest(unittest.TestCase):
    def test_live_name_prints_uds_address(self):
        r = FakeR(); session(r, "coord", beat_age=5)
        self.assertEqual(run(r, "coord"), (0, f"uds:{SOCK}", ""))

    def test_takeover_alias_resolves_to_new_name(self):
        r = FakeR(); session(r, "coord2", beat_age=5); r.h["lg:aliases"] = {"coord": "coord2"}
        self.assertEqual(run(r, "coord")[:2], (0, f"uds:{SOCK}"))

    def test_no_beat_exits_1_without_address(self):
        r = FakeR(); session(r, "gone")
        rc, out, err = run(r, "gone")
        self.assertEqual((rc, out), (1, "")); self.assertIn("not alive: gone (no beat", err)

    def test_unknown_name_exits_1(self):
        rc, out, err = run(FakeR(), "nobody")
        self.assertEqual((rc, out), (1, "")); self.assertIn("no such session", err)

    def test_missing_socket_exits_1(self):
        r = FakeR(); session(r, "nosock", socket="", beat_age=5)
        rc, out, err = run(r, "nosock")
        self.assertEqual((rc, out), (1, "")); self.assertIn("no messaging socket recorded", err)

    def test_idle_prints_address_and_warns(self):
        r = FakeR(); session(r, "sleepy", beat_age=LG.ALIVE_TTL + 600)
        rc, out, err = run(r, "sleepy")
        self.assertEqual((rc, out), (0, f"uds:{SOCK}")); self.assertIn("is idle", err)


if __name__ == "__main__":
    unittest.main()
