"""Imported FIRST by every stack-land test: points STACK_LAND_STATE at a temp dir before stack-land is loaded, so no
test can write the live stack state directory. The real dir's listing is recorded for the guard test."""
import os, re, tempfile
from pathlib import Path

REAL_STATE = Path.home() / ".claude/state/autobot-ai-d0/stacks"


def listing(d=REAL_STATE):
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


SANDBOX = tempfile.mkdtemp(prefix="stack-land-test-state-")
os.environ["STACK_LAND_STATE"] = SANDBOX


def _module_names():
    """Top-level names under STATE that stack-land itself owns (scratch repos, logs, lock), read from the module."""
    import importlib.machinery, importlib.util
    path = str(Path(__file__).resolve().parents[1] / "stack-land")
    ld = importlib.machinery.SourceFileLoader("sl_sandbox_names", path)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("sl_sandbox_names", ld))
    ld.exec_module(mod)
    top = lambda p: p.relative_to(mod.STATE).parts[0]
    return {top(mod.SCRATCH), top(mod.SCAN_SCRATCH), top(mod.SCAN_LOGS), ".lock", "verify-scratch"}


OWNED = _module_names()
LIVE_ID = re.compile(r"^\d{8}-\d{4}\.json$")


def snapshot(d=REAL_STATE):
    return {p.name: p.stat().st_mtime_ns for p in d.iterdir()} if d.is_dir() else {}


REAL_BEFORE = snapshot()


def test_written():
    """Names added to, or REWRITTEN in, the real state dir since import that are not a live stack id
    (<date>-<hhmm>.json) or a stack-land-owned name (scratch, logs, lock): what a test fixture ("s1.json",
    ".untested-main", "20261215-1426-s1.json") leaves. A live session may add or update its own stacks meanwhile."""
    now = snapshot()
    return [n for n, m in now.items() if REAL_BEFORE.get(n) != m and n not in OWNED and not LIVE_ID.match(n)]
