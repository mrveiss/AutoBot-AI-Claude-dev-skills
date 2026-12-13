"""stack-land generated-file regeneration (#180): merge a member whose only conflict is a regenerated file, run the
TARGET repo's regen recipe, commit the result. `git` is stack-land's scratch-repo runner (`git(*args) -> (rc, out,
err)`), `root` the scratch checkout. Nothing here names a project or a regen command.

Trust model: the recipe is trusted code (the base ref's copy), the merged tree is NOT. So the recipe never runs on
the checkout: the merged tree is exported WITHOUT .git into a temp dir and the recipe runs there in a sandbox
(`unshare -rnm`: no network, tmpfs over $HOME, /mnt, /run/user and /tmp; only the toolchain dirs bound back read-only;
allowlisted env, temp HOME). Only the GENERATED_FILES bytes are copied back; every other write is discarded.
node_modules is built OUTSIDE the sandbox from the BASE lockfile (`npm ci --ignore-scripts`, cached by lockfile hash)
and bound in read-only, so PR code (a lockfile/package.json edit) never reaches an install. No unshare: no regen.

Declaration, all read from the TRUSTED base ref (main for a landing sync, the stack base for a build):
  RECIPE_REL        executable, run from the export root; must leave every generated file it owns in place.
  NODEDIRS_REL      optional: one repo-relative dir per line (the dirs holding package.json + package-lock.json);
                    each gets a read-only node_modules from the base lockfile.
  STACK_LAND_REGEN_RO_BINDS  optional, os.pathsep-separated dirs bound read-only (the toolchain); default: the
                    prefixes of sys.executable's venv, python3, node and npm (never `/` or a dir holding $HOME)."""
import functools, hashlib, os, re, shutil, subprocess, sys, tempfile
from contextlib import contextmanager
from pathlib import Path

RECIPE_REL = os.environ.get("STACK_LAND_REGEN_RECIPE", ".stack-land/regen")
NODEDIRS_REL = os.environ.get("STACK_LAND_REGEN_NODEDIRS", ".stack-land/regen.nodedirs")
NEVER, RESOLVED, ALWAYS, DEFER = "never", "resolved", "always", "defer"   # when merge_member runs the recipe
# Regenerated shared files (#158, #180): ONE home, read by stack-land, ledger carry and pr-coordinator. A hand merge of
# a generated file is wrong anyway; a conflict confined to these is resolved and the recipe rewrites them.
GENERATED_FILES = ("autobot-frontend/src/types/generated/api.ts", "autobot-slm-frontend/src/types/generated/api.ts",
                   "openapi.json")
ENV_PASS = re.compile(r"^(PATH|PYTHONPATH|TERM|LANG|LC_.*)$")
UNSHARE = ["unshare", "-rnm", "--propagation", "private"]
# Runs INSIDE the namespace: a copy of / (so the hiding never touches the real mounts), tmpfs over the private dirs,
# the work dir + read-only binds mounted back, then chroot into it and run the recipe from the export root.
SANDBOX_SH = r"""set -eu
r=$1; w=$2; h=$3; shift 3
mount --rbind / "$r"
for d in "$h" /mnt /run/user /tmp; do
  if [ -d "$r$d" ]; then mount -t tmpfs tmpfs "$r$d"; fi
done
mkdir -p "$r$w"; mount --bind "$w" "$r$w"
while [ $# -gt 1 ]; do
  mkdir -p "$r$2"; mount --bind "$1" "$r$2"; mount -o remount,bind,ro "$r$2"; shift 2
done
exec chroot "$r" /bin/sh -c 'cd "$1/tree" && exec "$1/recipe"' sh "$w"
"""
PROBE_SH = 'mount --rbind / "$1" && chroot "$1" /bin/true'


class RegenError(Exception):
    """A per-member refusal (`defer` True: DEFERRED to the next stack, else REFUSED); never aborts a build."""
    def __init__(self, msg, gate=None, defer=False):
        super().__init__(msg)
        self.gate, self.defer = gate or "regen", defer


class Refusal(str):
    """The 'reason' of a member that merge_chain refused or deferred (vs a hand-written conflict, a plain str)."""
    kind = "REFUSED"


def refusal(err):
    out = Refusal(f"refused by gate {err.gate}: {err}")
    out.kind = "DEFERRED" if err.defer else "REFUSED"
    return out


def refusal_line(n, why):
    return f"{why.kind} #{n}: {why}"


def scrubbed_env(env=None, home=None):
    """The recipe's environment: an ALLOWLIST (PATH, PYTHONPATH, TERM, LANG, LC_*) of the caller's, a temp `home` with
    an empty XDG_CONFIG_HOME, and no git config at all. Never a token, credential helper or ssh agent."""
    out = {k: v for k, v in (os.environ if env is None else env).items() if ENV_PASS.match(k)}
    out.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    if home:
        out.update(HOME=str(home), XDG_CONFIG_HOME=str(Path(home) / "xdg"))
    return out


def _g(git, *args):
    """A git plumbing call whose failure is a RegenError (never a silently empty answer)."""
    rc, out, err = git(*args)
    if rc:
        raise RegenError(f"git {' '.join(args[:2])} failed (rc {rc}): {err[:160]}")
    return out


def recipe_problem(git, base):
    """"" when `base` carries an executable recipe, else why not (stack-wide: no regen for this stack)."""
    rc, out, _ = git("ls-tree", base, "--", RECIPE_REL)
    mode = out.split()[0] if rc == 0 and out else ""
    if mode == "100755":
        return ""
    found = f"found mode {mode}" if mode else "found none"
    return (f"no regen recipe declared: the target repo must carry an executable (100755) {RECIPE_REL} at "
            f"{base[:9]} ({found}); it runs from the export root and rewrites the generated files")


_ANNOUNCED = set()


def announce_disabled(problem, base):
    """ONE line per base when regen is off for the whole stack (members with generated-only conflicts are deferred)."""
    if problem and base not in _ANNOUNCED:
        _ANNOUNCED.add(base)
        print(f"REGEN DISABLED for this stack: {problem}; generated-file conflicts are deferred as before #180")


@contextmanager
def trusted_recipe(git, base):
    """The recipe as committed at `base` (the trusted ref), written outside the worktree; yields its path. Never the
    merged tree's copy: that one is PR content (#180 review: a PR could run its own code with the coordinator's env)."""
    problem = recipe_problem(git, base)
    if problem:
        raise RegenError(problem)
    text = _g(git, "show", f"{base}:{RECIPE_REL}")
    with tempfile.TemporaryDirectory(prefix="stack-regen-") as d:
        path = Path(d) / "recipe"
        path.write_text(text + "\n", encoding="utf-8")
        path.chmod(0o700)
        yield path


def node_dirs(git, base):
    """The dirs declared at `base` in NODEDIRS_REL (repo-relative; each holds package.json + package-lock.json)."""
    if not git("ls-tree", base, "--", NODEDIRS_REL)[1]:
        return []
    lines = [x.strip() for x in _g(git, "show", f"{base}:{NODEDIRS_REL}").splitlines()]
    dirs = [x for x in lines if x and not x.startswith("#")]
    bad = [x for x in dirs if x.startswith("/") or ".." in Path(x).parts]
    if bad:
        raise RegenError(f"{NODEDIRS_REL}: dirs must be repo-relative, got {bad[0]!r}")
    return dirs


def refuse_recipe_edit(git, base, head):
    """A member whose diff against `base` touches the recipe or its node dirs list is refused: never PR content."""
    files = _g(git, "diff", "--name-only", "--no-renames", f"{base}...{head}").split("\n")
    if RECIPE_REL in files or NODEDIRS_REL in files:
        raise RegenError(f"member head {head[:9]} modifies {RECIPE_REL} or {NODEDIRS_REL}; they come from the trusted "
                         f"base {base[:9]} and a PR may not change them", gate="regen-recipe")


def refuse_lockfile_edit(git, base, tree, dirs):
    """The tree to regenerate edits a declared package.json / lockfile: node_modules is built from the BASE lockfile,
    so such a tree is never regenerated (its member is refused)."""
    names = {f"{d}/{n}" for d in dirs for n in ("package.json", "package-lock.json")}
    hit = sorted(names & set(_g(git, "diff-tree", "-r", "--name-only", "--no-renames", base, tree).split()))
    if hit:
        raise RegenError(f"the tree to regenerate edits {hit[0]} (node_modules comes from the base lockfile)",
                         gate="regen-lockfile")


def resolve_generated(git, generated):
    """Take the running tip's side of every unmerged path when ALL of them are generated files (the recipe rewrites
    them next); None, nothing staged, for any hand-written conflict: those are never merged here. Else
    {path: (ours blob, theirs blob)}, kept for the no-op-recipe check."""
    files = git("diff", "--name-only", "--diff-filter=U")[1].split()
    if not files or any(f not in generated for f in files):
        return None
    blobs = {f: (git("rev-parse", f":2:{f}")[1], git("rev-parse", f":3:{f}")[1]) for f in files}
    ok = all(git("checkout", "--ours", "--", f)[0] == 0 and git("add", "--", f)[0] == 0 for f in files)
    return blobs if ok else None


def tree_paths(git, before, after):
    return set(_g(git, "diff-tree", "-r", "--name-only", before, after).split())


@functools.lru_cache(maxsize=1)
def sandbox_problem():
    """"" when `unshare -rnm` + mount + chroot work here, else why not. Cached: without it nothing is ever run."""
    if not shutil.which("unshare"):
        return "regen sandbox unavailable: unshare not found"
    with tempfile.TemporaryDirectory(prefix="stack-regen-probe-") as d:
        p = subprocess.run([*UNSHARE, "sh", "-c", PROBE_SH, "sh", d], capture_output=True, text=True,
                           encoding="utf-8")
    if p.returncode:
        return f"regen sandbox unavailable (unshare rc {p.returncode}): {p.stderr.strip()[-160:]}"
    return ""


def _covers_home(path, home):
    return path == "/" or home == path or home.startswith(path.rstrip("/") + "/")


def _hidden(path, home):
    """True when the sandbox's tmpfs overlays hide `path` (only those need binding back; the rest stays visible)."""
    return any(path == d or path.startswith(d + "/") for d in (home, "/mnt", "/run/user", "/tmp"))


def toolchain_binds(home):
    """Dirs bound read-only into the sandbox: STACK_LAND_REGEN_RO_BINDS (os.pathsep list) or the prefixes of the
    running venv, python3 and node, those the tmpfs overlays hide (the rest stays visible). A dir that is / or holds
    $HOME would undo the hiding: refused (explicit) or skipped (derived)."""
    raw = os.environ.get("STACK_LAND_REGEN_RO_BINDS")
    if raw is not None:
        dirs = [os.path.realpath(x) for x in raw.split(os.pathsep) if x]
        bad = [x for x in dirs if _covers_home(x, home)]
        if bad:
            raise RegenError(f"STACK_LAND_REGEN_RO_BINDS entry {bad[0]} would expose $HOME", gate="regen-sandbox")
        return [x for x in dirs if _hidden(x, home)]
    dirs = {os.path.realpath(sys.prefix)}
    for exe in ("python3", "node"):
        found = shutil.which(exe)
        if found:
            dirs.add(os.path.dirname(os.path.dirname(os.path.realpath(found))))
    return sorted(x for x in dirs if _hidden(x, home) and not _covers_home(x, home))


def cache_root():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "stack-land-regen"


def node_modules_for(git, base, d):
    """A node_modules built from the BASE lockfile of dir `d` (`npm ci --ignore-scripts`), cached by lockfile hash."""
    blobs = [_g(git, "rev-parse", f"{base}:{d}/{n}") for n in ("package.json", "package-lock.json")]
    final = cache_root() / hashlib.sha256("\n".join(blobs).encode()).hexdigest()[:24]
    if not (final / "node_modules").is_dir():
        _npm_ci(git, base, d, final)
    return final / "node_modules"


def _npm_ci(git, base, d, final):
    final.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="build-", dir=final.parent))
    try:
        for n in ("package.json", "package-lock.json"):
            (tmp / n).write_text(_g(git, "show", f"{base}:{d}/{n}") + "\n", encoding="utf-8")
        env = {**scrubbed_env(home=tmp), "npm_config_cache": str(final.parent / "npm-cache")}
        p = subprocess.run(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=str(tmp),
                           capture_output=True, text=True, encoding="utf-8", env=env)
        if p.returncode:
            raise RegenError(f"npm ci from the base lockfile of {d} failed: {(p.stdout + p.stderr).strip()[-200:]}")
        try:
            os.rename(tmp, final)
        except OSError:
            if not (final / "node_modules").is_dir():
                raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def export_tree(root, tree, dest):
    """`tree` exported WITHOUT .git into `dest` (git archive | tar -x)."""
    dest.mkdir(parents=True)
    a = subprocess.run(["git", "-C", str(root), "archive", "--format=tar", tree], capture_output=True,
                       env=scrubbed_env())
    t = subprocess.run(["tar", "-x", "-C", str(dest)], input=a.stdout, capture_output=True) if a.returncode == 0 else a
    if a.returncode or t.returncode:
        raise RegenError(f"cannot export tree {tree[:9]}: {(a.stderr + t.stderr).decode(errors='replace')[:160]}")


def run_sandboxed(work, binds, home):
    """Run work/recipe from work/tree in the sandbox; RegenError on failure. Only `binds` (src, dst) pairs and the
    work dir are visible from the real filesystem; $HOME, /mnt, /run/user and /tmp are empty tmpfs."""
    (work / "home" / "xdg").mkdir(parents=True)
    flat = [x for pair in binds for x in pair]
    with tempfile.TemporaryDirectory(prefix="stack-regen-root-") as r:
        p = subprocess.run([*UNSHARE, "sh", "-c", SANDBOX_SH, "sh", r, str(work), home, *flat], cwd=str(work),
                           capture_output=True, text=True, encoding="utf-8", env=scrubbed_env(home=work / "home"))
    if p.returncode:
        raise RegenError(f"regen recipe failed (rc {p.returncode}): {(p.stdout + p.stderr).strip()[-300:]}")


def copy_back(root, export, generated, present):
    """Copy ONLY the generated files from the export into `root` (every other write is discarded). Returns the paths
    written; RegenError when the recipe dropped a generated file the tree has, or left a non-regular file."""
    out, exp, top = [], export.resolve(), Path(root).resolve()
    for p in generated:
        src = export / p
        if not (src.exists() or src.is_symlink()):
            if p in present:
                raise RegenError(f"regen recipe did not leave {p} in place")
            continue
        dst = Path(root) / p
        if src.is_symlink() or not src.is_file() or not src.resolve().is_relative_to(exp):
            raise RegenError(f"regen recipe left {p} as something other than a regular file")
        if not dst.parent.resolve(strict=False).is_relative_to(top):
            raise RegenError(f"{p} would be written outside the scratch checkout")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.unlink(missing_ok=True)
        shutil.copyfile(src, dst)
        out.append(p)
    return out


def run_recipe(root, generated, git, recipe, base):
    """Run `recipe` (the trusted copy) on a .git-less EXPORT of the merged tree, sandboxed, and copy back only the
    generated files, staged. True when that changed the tree. RegenError: sandbox unavailable (deferred), lockfile
    edit, recipe failure, a missing generated file. Anything else the recipe writes is simply discarded."""
    before, dirs, home = _g(git, "write-tree"), node_dirs(git, base), os.path.realpath(Path.home())
    refuse_lockfile_edit(git, base, before, dirs)
    why = sandbox_problem()
    if why:
        raise RegenError(why, gate="regen-sandbox", defer=True)
    present = set(_g(git, "ls-tree", "-r", "--name-only", before, "--", *generated).split())
    with tempfile.TemporaryDirectory(prefix="stack-regen-") as w:
        work = Path(os.path.realpath(w))
        export_tree(root, before, work / "tree")
        shutil.copyfile(recipe, work / "recipe")
        (work / "recipe").chmod(0o700)
        binds = [(x, x) for x in toolchain_binds(home)]
        binds += [(str(node_modules_for(git, base, d)), str(work / "tree" / d / "node_modules")) for d in dirs]
        run_sandboxed(work, binds, home)
        written = copy_back(root, work / "tree", generated, present)
    if written:
        _g(git, "add", "-A", "--", *written)
    return bool(tree_paths(git, before, _g(git, "write-tree")))


def refuse_noop(git, blobs):
    """A resolved conflict whose regenerated file is byte-identical to our side while the other side differed means
    the recipe never regenerated it: refuse (the stack would carry only the tip's copy)."""
    for f, (ours, theirs) in blobs.items():
        if ours and theirs and ours != theirs and git("rev-parse", f":0:{f}")[1] == ours:
            raise RegenError(f"regen recipe left {f} identical to the running tip's copy although the member changed "
                             "it: the recipe did not regenerate it (no-op recipe)")


def _unresolved(files, generated, policy, text):
    """("refused", ...) for a generated-only conflict under DEFER (no usable regen here), else a plain conflict."""
    if policy == DEFER and files and all(f in generated for f in files):
        return "refused", (files, refusal(RegenError(
            f"conflict confined to generated {files[0]} and regeneration is unavailable here (no recipe at base, or "
            "a fork-tainted position); next stack", gate="regen-defer", defer=True)))
    return "conflict", (files, text[:300])


def merge_member(git, root, generated, head, msg, policy, base):
    """No-ff merge of `head` into the checked-out tip as ONE commit. A conflict confined to `generated` is resolved
    (never hand-merged; under DEFER it is returned as ("refused", ...) instead); the recipe, read from the trusted ref
    `base`, runs when `policy` is ALWAYS, or RESOLVED and a conflict was resolved. Returns (state, info):
    ("conflict"|"refused", (unmerged files, text)) | ("contained", None) | ("merged", regen), `regen` True when the
    commit carries resolved or regenerated content. RegenError (a per-member refusal) leaves the tip clean."""
    refuse_recipe_edit(git, base, head)
    rc, out, err = git("merge", "--no-ff", "--no-commit", head)
    if git("rev-parse", "-q", "--verify", "MERGE_HEAD")[0]:
        return ("contained", None) if not rc else ("conflict", ([], (out + " " + err).strip()[:300]))
    blobs = None
    if rc:
        files = git("diff", "--name-only", "--diff-filter=U")[1].split()
        blobs = None if policy == DEFER else resolve_generated(git, generated)
        if blobs is None:
            git("merge", "--abort")
            return _unresolved(files, generated, policy, (out + " " + err).strip())
    ran = False
    if policy == ALWAYS or (policy == RESOLVED and blobs):
        try:
            with trusted_recipe(git, base) as recipe:
                ran = run_recipe(root, generated, git, recipe, base)
            refuse_noop(git, blobs or {})
        except RegenError:
            _g(git, "reset", "-q", "--hard")
            raise
    git("commit", "-q", "-m", msg, check=True)
    return "merged", bool(blobs) or ran


def sync_into_head(git, root, generated, main, head, msg):
    """The sync commit for a member head: ONE merge commit of `main` into `head` (parents head, main -- the shape
    the ledger's clean-merge carry verifies), generated conflicts resolved, recipe run. Returns (state, info) as
    merge_member, with the new commit in `info` instead of the flag when merged."""
    refuse_recipe_edit(git, main, head)
    git("checkout", "-q", "-f", "--detach", head, check=True)
    state, info = merge_member(git, root, generated, main, msg, ALWAYS, main)
    return (state, git("rev-parse", "HEAD")[1]) if state == "merged" else (state, info)


def reached_tree(git, main, sha):
    """The tree main reaches when `sha` is merged into it (what `gh pr merge --merge` produces)."""
    git("checkout", "-q", "-f", "--detach", main, check=True)
    git("merge", "--no-ff", "-q", "-m", "tree probe", sha, check=True)
    return git("rev-parse", "HEAD^{tree}")[1]


def tree_refusal(git, s, new, main):
    """"" when merging `new` into `main` reaches the tree the stack tested at position `s`, else the refusal text."""
    got = reached_tree(git, main, new)
    if got == s["tree"]:
        return ""
    return (f"#{s['pr']} refused by gate regen-tree: main would reach {got[:9]} != tree {s['tree'][:9]} the stack "
            "tested at this position (the regenerated file differs from the tested one)")
