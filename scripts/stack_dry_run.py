"""--dry-run (#328): ONE guard for every write stack-land can make, so a dry run mutates nothing.

stack-land routes every gh / git / ledger-script call through pr-coordinator's `sh_rc` / `sh` and every state file
write through its `write_atomic`; `arm` wraps those three once. Under dry-run a call whose argv names a mutating verb
prints `DRY-RUN: would <argv>` and returns a neutral result instead of running; a read passes through untouched.
The few writes that bypass those primitives (state unlinks, marker files, the detached scan) ask `skip` first.
`write_verb` is the single classifier; the guard test in stack_dry_run_test.py pins it."""
import functools, os

DRY = [False]

GH_WRITES = {
    "pr": {"merge", "edit", "comment", "close", "reopen", "create", "ready", "review", "lock", "unlock"},
    "run": {"rerun", "cancel", "delete"},
    "workflow": {"run", "enable", "disable"},
    "issue": {"create", "edit", "comment", "close", "reopen", "delete", "transfer", "pin", "unpin", "lock", "unlock"},
    "label": {"create", "edit", "delete"},
    "release": {"create", "edit", "delete", "upload"},
    "repo": {"create", "edit", "delete", "rename", "archive", "fork", "sync"},
}
GH_WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}
GH_BODY_FLAGS = {"-f", "-F", "--field", "--raw-field", "--input"}
LEDGER_READS = {"sessions", "whoami", "addr", "who", "claims", "prs", "holds", "stacks", "events", "watch", "poll"}
GIT_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree"}


def git_verb(args):
    """The git subcommand of `args` (global options skipped), "" when there is none."""
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a in GIT_OPTS_WITH_VALUE:
            skip = True
        elif not a.startswith("-"):
            return a
    return ""


def gh_api_writes(args):
    """True when `gh api` args name a mutating method (-X/--method, also glued as -XPOST) or send a body."""
    for i, a in enumerate(args):
        if a in ("-X", "--method") and i + 1 < len(args) and args[i + 1].upper() in GH_WRITE_METHODS:
            return True
        if a.startswith("-X") and a[2:].upper() in GH_WRITE_METHODS:
            return True
        if a.startswith("--method=") and a[9:].upper() in GH_WRITE_METHODS:
            return True
        if a in GH_BODY_FLAGS:
            return True
    return False


def write_verb(argv):
    """The mutating verb of an argv ("gh run rerun", "git push", "ledger hold", "gh api -X POST"), "" for a read."""
    args = [str(a) for a in argv]
    if not args:
        return ""
    prog, rest = os.path.basename(args[0]), args[1:]
    if prog == "gh":
        if rest[:1] == ["api"]:
            return "gh api (mutating)" if gh_api_writes(rest[1:]) else ""
        if len(rest) > 1 and rest[1] in GH_WRITES.get(rest[0], ()):
            return f"gh {rest[0]} {rest[1]}"
    if prog == "git" and git_verb(rest) == "push":
        return "git push"
    if prog == "ledger":
        verbs = ledger_verbs(rest)
        if verbs and verbs[0] not in LEDGER_READS:
            return f"ledger {verbs[0]}"
    return ""


def ledger_verbs(rest):
    """The positional words of a ledger argv (`--as NAME` and other flags skipped)."""
    out, skip_next = [], False
    for a in rest:
        if skip_next:
            skip_next = False
        elif a == "--as":
            skip_next = True
        elif not a.startswith("-"):
            out.append(a)
    return out


def describe(argv, limit=160):
    return " ".join(str(a) for a in argv)[:limit]


def skip(what):
    """True (after printing the DRY-RUN line) under --dry-run: the caller leaves its own write undone."""
    if DRY[0]:
        print(f"DRY-RUN: would {what}")
    return DRY[0]


def guarded_run(real, neutral):
    """`real` (an sh_rc / sh) that, under dry-run, reports a mutating argv and returns `neutral` instead of running."""
    @functools.wraps(real)
    def run(*cmd, **kw):
        if DRY[0] and write_verb(cmd):
            print(f"DRY-RUN: would {describe(cmd)}")
            return neutral
        return real(*cmd, **kw)
    run.unguarded = real
    return run


def guarded_write(real):
    """`real` (write_atomic) that, under dry-run, reports the state file it would write and writes nothing."""
    @functools.wraps(real)
    def write(path, text):
        if skip(f"write {os.path.basename(str(path))}"):
            return None
        return real(path, text)
    write.unguarded = real
    return write


def arm(mod):
    """Wrap pr-coordinator's three write-capable primitives once (idempotent)."""
    if getattr(mod.sh_rc, "unguarded", None):
        return
    mod.sh_rc = guarded_run(mod.sh_rc, (0, "", ""))
    mod.sh = guarded_run(mod.sh, "")
    mod.write_atomic = guarded_write(mod.write_atomic)
