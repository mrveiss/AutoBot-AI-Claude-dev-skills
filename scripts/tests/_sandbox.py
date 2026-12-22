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
    """The redis calls the shared live-stack record (#323) makes: hashes, a set, TTLs, and a pipeline with WATCH
    (execute raises WatchError when a watched key changed since watch). `down` = an exception every call raises (an
    unreachable ledger); `before_execute` = callbacks run at the start of each execute (a racing builder)."""
    def __init__(self):
        self.h, self.sets, self.ttl, self.ver, self.down, self.before_execute = {}, {}, {}, {}, None, []

    def _up(self):
        if self.down:
            raise self.down

    def _bump(self, k):
        self.ver[k] = self.ver.get(k, 0) + 1

    def hget(self, k, f):
        self._up()
        return self.h.get(k, {}).get(f)

    def hgetall(self, k):
        self._up()
        return dict(self.h.get(k, {}))

    def smembers(self, k):
        self._up()
        return set(self.sets.get(k, set()))

    def exists(self, k):
        self._up()
        return 1 if k in self.h else 0

    def srem(self, k, *ids):
        self._up()
        for i in ids:
            self.apply(("srem", k, i))

    def pipeline(self):
        self._up()
        return FakePipe(self)

    def expire_claims(self):
        """The TTL of every key that has one has passed."""
        for k in list(self.ttl):
            self.h.pop(k, None)
        self.ttl.clear()

    def apply(self, op):
        name, k, *a = op
        if name == "sadd" and a[0] not in self.sets.setdefault(k, set()):
            self.sets[k].add(a[0])
            self._bump(k)
        elif name == "srem" and a[0] in self.sets.get(k, set()):
            self.sets[k].discard(a[0])
            self._bump(k)
        elif name == "hset":
            self.h.setdefault(k, {}).update(a[0])
            self._bump(k)
        elif name == "hsetnx":
            self.h.setdefault(k, {}).setdefault(*a)
        elif name == "delete":
            self._bump(k)
            self.h.pop(k, None)
            self.ttl.pop(k, None)
        elif name == "expire":
            self.ttl[k] = a[0]
        elif name == "persist":
            self.ttl.pop(k, None)

    def delete(self, k):
        self._up()
        had = k in self.h
        self.apply(("delete", k))
        return 1 if had else 0


class FakePipe:
    """Reads run at once, writes queue until execute (as redis-py does); execute checks the WATCHed set."""
    def __init__(self, ledger):
        self.l, self.q, self.watched = ledger, [], None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def watch(self, k):
        self.watched = (k, self.l.ver.get(k, 0))

    def unwatch(self):
        self.watched = None

    def multi(self):
        pass

    def hget(self, k, f):
        return self.l.hget(k, f)

    def smembers(self, k):
        return self.l.smembers(k)

    def exists(self, k):
        return self.l.exists(k)

    def execute(self):
        self.l._up()
        for cb in list(self.l.before_execute):
            self.l.before_execute.remove(cb)
            cb()
        if self.watched and self.l.ver.get(self.watched[0], 0) != self.watched[1]:
            from redis.exceptions import WatchError
            raise WatchError("watched key changed")
        for op in self.q:
            self.l.apply(op)
        self.q.clear()


for _name in ("sadd", "srem", "hset", "hsetnx", "delete", "expire", "persist"):
    def _queue(self, k, *a, _n=_name, **kw):
        self.q.append((_n, k, *([kw["mapping"]] if "mapping" in kw else a)))
    setattr(FakePipe, _name, _queue)


def fake_ledger(test, sl, files=False):
    """Point module `sl`'s live-stack record at an in-memory ledger for `test`; returns it. `files`: also give every
    stack's members empty changed-file sets (a build claims its stack with them before dispatching)."""
    from unittest import mock
    ledger = FakeLedger()
    patches = [mock.patch.object(sl, "live_redis", return_value=ledger)]
    if files:
        patches.append(mock.patch.object(sl, "member_files", side_effect=lambda st: {x["pr"]: set() for x in st["prs"]}))
    for patch in patches:
        patch.start()
        test.addCleanup(patch.stop)
    return ledger
