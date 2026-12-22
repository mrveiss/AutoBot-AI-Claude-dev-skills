"""--dry-run (#328): ONE guard for every write stack-land can make, so a dry run mutates nothing.

stack-land routes every gh / git / ledger-script call through pr-coordinator's `sh_rc` / `sh` and every state file
write through its `write_atomic`; `arm` wraps those three once. Under dry-run a call whose argv names a mutating verb
prints `DRY-RUN: would <argv>` and returns a neutral result instead of running; a read passes through untouched.
The few writes that bypass those primitives (state unlinks, marker files, the detached scan) ask `skip` first.
`write_verb` is the single classifier; the guard test in stack_dry_run_test.py pins it. Scope: gh is a fail-safe
allowlist of read forms; git is guarded for the remote-affecting verb `push` only (local scratch-repo ref writers are
follow-up issue #337); ledger is an allowlist of read verbs."""
import functools, os, re

DRY = [False]

# gh is a fail-safe ALLOWLIST: only these (command, subcommand) read forms run under dry-run, anything else is a write.
GH_READS = {
    "pr": {"view", "list", "status", "diff", "checks"}, "run": {"view", "list", "watch",
            "download"},    # download: caller is pr-coordinator read_preboard, which writes only into a TemporaryDirectory
    "issue": {"view", "list", "status"}, "repo": {"view", "list"}, "auth": {"status"},
    "label": {"list"}, "workflow": {"view", "list"}, "release": {"view", "list"}, "search": None,
}
GH_VALUE_FLAGS = {"-R", "--repo", "--hostname", "-H", "--header", "-q", "--jq", "-t", "--template", "--cache", "-p",
                  "--preview", "-X", "--method", "-f", "-F", "--field", "--raw-field", "--input"}
GH_READ_METHODS = {"GET", "HEAD"}
FIELD_FLAGS = ("-f", "-F", "--field", "--raw-field")
MUTATION_RE = re.compile(r"\bmutation\b")
# ONE left-to-right pass, strings first: a `#` inside a string is not a comment, a `mutation` inside either is not code.
TOKEN_RE = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|#[^\n]*')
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


def api_fields(args):
    """[(key, value)] of every -f/-F/--field/--raw-field in `args`, spaced or glued (-fk=v, --field=k=v)."""
    out = []
    for i, a in enumerate(args):
        glued = next((a[len(f):].lstrip("=") for f in FIELD_FLAGS if a.startswith(f) and len(a) > len(f)
                      and (a[len(f)] == "=" or not f.startswith("--"))), None)
        if glued is None and a in FIELD_FLAGS and i + 1 < len(args):
            glued = args[i + 1]
        if glued is not None:
            out.append(tuple(glued.split("=", 1)) if "=" in glued else (glued, ""))
    return out


def api_method(args):
    """The explicit -X/--method of `args` (upper-cased), "" when none is given."""
    for i, a in enumerate(args):
        if a in ("-X", "--method") and i + 1 < len(args):
            return args[i + 1].upper()
        if a.startswith("--method="):
            return a[9:].upper()
        if a.startswith("-X") and len(a) > 2:
            return a[2:].upper()
    return ""


def read_query_file(path):
    """The text of a `query=@file` document, None when it is stdin or unreadable (counted as a write)."""
    if path == "-":
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def graphql_mutates(args):
    """True unless `args` carry a query that parses as a read: the `query=` value (inline, or `@file`) has its comments
    and string literals dropped and must not contain a `mutation` operation. Unparseable counts as a write."""
    queries = [v for k, v in api_fields(args) if k == "query"]
    if len(queries) != 1:
        return True
    q = queries[0]
    if q.startswith("@"):
        q = read_query_file(q[1:])
    if not q:
        return True
    q = TOKEN_RE.sub(lambda m: '""' if m.group(0)[0] == '"' else "", q)
    return bool(MUTATION_RE.search(q)) or not q.strip()


def gh_api_writes(args):
    """True when `gh api` args can mutate: a non-GET method, a body (--input, or a field on a non-graphql call), or a
    graphql document that is not provably a read."""
    if api_method(args) not in GH_READ_METHODS | {""}:
        return True
    if any(a == "--input" or a.startswith("--input=") for a in args):
        return True
    if "graphql" in args:
        return graphql_mutates(args)
    return bool(api_fields(args))


def gh_words(args):
    """The positional words of a gh argv, global and per-command flags (with their values) skipped, so
    `gh -R o/r pr merge 5` and `gh pr --repo o/r merge 5` both read as pr, merge, 5."""
    words, skip_next = [], False
    for a in args:
        if skip_next:
            skip_next = False
        elif a in GH_VALUE_FLAGS:
            skip_next = True
        elif not a.startswith("-"):
            words.append(a)
    return words


def gh_write(args):
    """The mutating verb of a gh argv, "" for a listed read form. Anything unlisted is a write."""
    words = gh_words(args)
    if not words:
        return ""
    if words[0] == "api":
        return "gh api (mutating)" if gh_api_writes(args) else ""
    reads = GH_READS.get(words[0], set())
    if reads is None or (len(words) > 1 and words[1] in reads):
        return ""
    return "gh " + " ".join(words[:2])


def write_verb(argv):
    """The mutating verb of an argv ("gh run rerun", "git push", "ledger hold", "gh api -X POST"), "" for a read."""
    args = [str(a) for a in argv]
    if not args:
        return ""
    prog, rest = os.path.basename(args[0]), args[1:]
    if prog == "gh":
        return gh_write(rest)
    if prog == "git":
        return "git push" if git_verb(rest) == "push" else ""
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


def guarded_ci_red(real, read):
    """`ci_red_update` that, under dry-run, only reads: it would create the state dir and a lock file before writing."""
    @functools.wraps(real)
    def update(mutate, path=None):
        if skip("update ci-red.json"):
            return read(path) if path else read()
        return real(mutate, path)
    update.unguarded = real
    return update


def arm(mod):
    """Wrap pr-coordinator's three write-capable primitives once (idempotent)."""
    if getattr(mod.sh_rc, "unguarded", None):
        return
    mod.sh_rc = guarded_run(mod.sh_rc, (0, "", ""))
    mod.sh = guarded_run(mod.sh, "")
    mod.write_atomic = guarded_write(mod.write_atomic)
    mod.ci_red_update = guarded_ci_red(mod.ci_red_update, mod.ci_red_read)
