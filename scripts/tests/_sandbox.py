"""Imported FIRST by every stack-land test: points STACK_LAND_STATE at a temp dir before stack-land is loaded, so no
test can write the live stack state directory. The real dir's listing is recorded for the guard test."""
import os, re, tempfile
from pathlib import Path

REAL_STATE = Path.home() / ".claude/state/autobot-ai-d0/stacks"


def listing(d=REAL_STATE):
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


SANDBOX = tempfile.mkdtemp(prefix="stack-land-test-state-")
os.environ["STACK_LAND_STATE"] = SANDBOX


def _fixture_ids():
    """Stack ids the suite itself writes: every `"id": "X"` / `sid="X"` literal of the stack tests, plus the isolation
    test's own `keep`. A positive list: the live loop's files (.done-*, .red-*, *.keeper-seen, archive-retired-*, real
    stack ids) are never named here, so they can never be flagged."""
    ids = {"keep"}
    live_shape = re.compile(r"\d{8}-\d{4}")
    for f in Path(__file__).resolve().parent.glob("stack*_test.py"):
        ids |= set(re.findall(r"""(?:"id"\s*:\s*|\bsid\s*=\s*)["']([\w-]+)["']""", f.read_text(encoding="utf-8")))
    return {i for i in ids if not live_shape.fullmatch(i)}     # a live stack id is never a fixture id


FIXTURE_IDS = _fixture_ids()
FIXTURE_NAME = re.compile(r"^(?:\d{8}-\d{4}-)?(?:%s)\.json$" % "|".join(map(re.escape, sorted(FIXTURE_IDS))))


def suite_can_create(name):
    """True for a name a stack test creates in a state dir: `<fixture id>.json`, `<date>-<hhmm>-<fixture id>.json`
    or `.untested-main`."""
    return name == ".untested-main" or bool(FIXTURE_NAME.match(name))


def snapshot(d=REAL_STATE):
    return {p.name: p.stat().st_mtime_ns for p in d.iterdir()} if d.is_dir() else {}


REAL_BEFORE = snapshot()


def test_written():
    """Names added to, or REWRITTEN in, the real state dir since import that the suite can create (suite_can_create):
    what a test fixture ("s1.json", ".untested-main", "20261215-1426-s1.json") leaves. Anything else there belongs to
    the live loop and is not this suite's to judge."""
    now = snapshot()
    return [n for n, m in now.items() if REAL_BEFORE.get(n) != m and suite_can_create(n)]
