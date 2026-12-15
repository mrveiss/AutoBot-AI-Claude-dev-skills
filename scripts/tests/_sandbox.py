"""Imported FIRST by every stack-land test: points STACK_LAND_STATE at a temp dir before stack-land is loaded, so no
test can write the live stack state directory. The real dir's listing is recorded for the guard test."""
import os, tempfile
from pathlib import Path

REAL_STATE = Path.home() / ".claude/state/autobot-ai-d0/stacks"


def listing(d=REAL_STATE):
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


REAL_BEFORE = listing()
SANDBOX = tempfile.mkdtemp(prefix="stack-land-test-state-")
os.environ["STACK_LAND_STATE"] = SANDBOX


def test_written():
    """Names that appeared in the real state dir since import and are NOT a live stack id (<date>-<hhmm>.json), the
    scratch dirs or the lock: what a test fixture ("s1.json", ".untested-main") leaves. A live session may add its own
    stacks meanwhile, so the guard cannot demand a byte-identical listing."""
    import re
    live = re.compile(r"^\d{8}-\d{4}(-.*)?\.json$|^_scratch$|^verify-scratch$|^conflict-scan$|^\.lock$")
    return [n for n in listing() if n not in REAL_BEFORE and not live.match(n)]
