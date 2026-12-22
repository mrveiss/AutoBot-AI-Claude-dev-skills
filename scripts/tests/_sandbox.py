"""Imported FIRST by every stack-land test: points STACK_LAND_STATE at a temp dir before stack-land is loaded, so no
test can write the live stack state directory. Leaks are detected by an audit hook that records every write-mode
open, rename, remove or mkdir UNDER the real state dir made by this process: the live landing loop is another process
and can never be flagged, and no file name is ever matched."""
import os, sys, tempfile
from pathlib import Path

REAL_STATE = Path.home() / ".claude/state/autobot-ai-d0/stacks"
SANDBOX = tempfile.mkdtemp(prefix="stack-land-test-state-")
os.environ["STACK_LAND_STATE"] = SANDBOX
LEAKS = []
_REAL = str(REAL_STATE)
_PATH_EVENTS = {"os.rename": (0, 1), "os.remove": (0,), "os.rmdir": (0,), "os.mkdir": (0,), "shutil.move": (0, 1)}


def under_real(p):
    try:
        q = os.path.abspath(os.fsdecode(p))
        return q == _REAL or q.startswith(_REAL + os.sep)
    except (TypeError, ValueError):
        return False


def write_open(mode, flags):
    wr = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
    return (isinstance(flags, int) and bool(flags & wr)) or (isinstance(mode, str) and any(c in mode for c in "wax+"))


def _hook(event, args):
    if event == "open" and under_real(args[0]) and write_open(args[1], args[2]):
        LEAKS.append(("open", os.fsdecode(args[0])))
    elif event in _PATH_EVENTS and any(under_real(args[i]) for i in _PATH_EVENTS[event] if i < len(args)):
        LEAKS.append((event, os.fsdecode(args[0])))


sys.addaudithook(_hook)


def test_written():
    """(event, path) of every write this process made under the real state dir since import."""
    return list(LEAKS)


class FakeLedger:
    """The redis calls the shared live-stack record (#323) makes: hashes under keys, scan, delete. `down` = an
    exception every call raises (an unreachable ledger)."""
    def __init__(self):
        self.h, self.down = {}, None

    def _up(self):
        if self.down:
            raise self.down

    def hset(self, k, mapping=None, **kw):
        self._up()
        self.h.setdefault(k, {}).update(mapping or {})

    def hget(self, k, f):
        self._up()
        return self.h.get(k, {}).get(f)

    def hgetall(self, k):
        self._up()
        return dict(self.h.get(k, {}))

    def delete(self, k):
        self._up()
        return 1 if self.h.pop(k, None) is not None else 0

    def scan_iter(self, pat):
        self._up()
        return [k for k in list(self.h) if k.startswith(pat.rstrip("*"))]


def fake_ledger(test, sl):
    """Point module `sl`'s live-stack record at an in-memory ledger for `test`; returns it."""
    from unittest import mock
    ledger = FakeLedger()
    patch = mock.patch.object(sl, "live_redis", return_value=ledger)
    patch.start()
    test.addCleanup(patch.stop)
    return ledger
