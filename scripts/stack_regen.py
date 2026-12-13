"""stack-land generated-file regeneration (#180): merge a member whose only conflict is a regenerated file, run the
TARGET repo's regen recipe, commit the result. Pure git + one subprocess; `git` is stack-land's scratch-repo runner
(`git(*args) -> (rc, out, err)`), `root` the scratch checkout. Nothing here names a project or a regen command.

Recipe declaration (the one lookup): an executable file at RECIPE_REL in the target repo, run from the repo root. It
is read from the TRUSTED base ref (main for a landing sync, the stack base for a build), never from the merged tree,
and run with a scrubbed environment. It must leave the regenerated files (a subset of the generated list) rewritten
in the working tree and exit 0. Missing, not executable, failing, a no-op on a conflict, or touching any other file
(index, worktree, untracked or ignored): RegenError, never a silent fallback to deferring."""
import os, re, subprocess, tempfile
from contextlib import contextmanager
from pathlib import Path

RECIPE_REL = os.environ.get("STACK_LAND_REGEN_RECIPE", ".stack-land/regen")
NEVER, RESOLVED, ALWAYS = "never", "resolved", "always"   # when merge_member runs the recipe
# Regenerated shared files (#158, #180): ONE home, read by stack-land, ledger carry and pr-coordinator. A hand merge of
# a generated file is wrong anyway; a conflict confined to these is resolved and the recipe rewrites them.
GENERATED_FILES = ("autobot-frontend/src/types/generated/api.ts", "autobot-slm-frontend/src/types/generated/api.ts",
                   "openapi.json")
SECRET_ENV = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|API_?KEY|ASKPASS|SSH_AUTH_SOCK|GCM_", re.I)


class RegenError(Exception):
    def __init__(self, msg, gate=None):
        super().__init__(msg)
        self.gate = gate or "regen"


def scrubbed_env(env=None):
    """The recipe's environment: the caller's minus every token/secret/credential-helper variable (PATH, HOME and the
    rest stay). The recipe is trusted code, but it must never see the coordinator's credentials."""
    return {k: v for k, v in (os.environ if env is None else env).items() if not SECRET_ENV.search(k)}


@contextmanager
def trusted_recipe(git, base):
    """The recipe as committed at `base` (the trusted ref), written outside the worktree; yields its path. Never the
    merged tree's copy: that one is PR content (#180 review: a PR could run its own code with the coordinator's env)."""
    rc, out, _ = git("ls-tree", base, "--", RECIPE_REL)
    mode = out.split()[0] if rc == 0 and out else ""
    if mode != "100755":
        raise RegenError(f"no regen recipe declared: the target repo must carry an executable {RECIPE_REL} at "
                         f"{base[:9]} (run from the repo root; rewrites the generated files, exits 0)")
    rc, text, err = git("show", f"{base}:{RECIPE_REL}")
    if rc:
        raise RegenError(f"cannot read the regen recipe at {base[:9]}: {err[:120]}")
    with tempfile.TemporaryDirectory(prefix="stack-regen-") as d:
        path = Path(d) / "recipe"
        path.write_text(text + "\n", encoding="utf-8")
        path.chmod(0o700)
        yield path


def refuse_recipe_edit(git, base, head):
    """A member whose diff against `base` touches the recipe is refused: the recipe is never PR content."""
    files = git("diff", "--name-only", f"{base}...{head}")[1].split("\n")
    if RECIPE_REL in files:
        raise RegenError(f"member head {head[:9]} modifies {RECIPE_REL}; the recipe comes from the trusted base "
                         f"{base[:9]} and a PR may not change it", gate="regen-recipe")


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
    return set(git("diff-tree", "-r", "--name-only", before, after)[1].split())


def run_recipe(root, generated, git, recipe):
    """Run `recipe` (the trusted copy, scrubbed env) in `root`, stage what it changed. True when it changed a file;
    RegenError on failure or when the FULL tree (index, worktree, untracked, ignored) differs outside `generated`."""
    before, ignored = git("write-tree")[1], set(git("ls-files", "-o", "-i", "--exclude-standard")[1].split())
    p = subprocess.run([str(recipe)], cwd=str(root), capture_output=True, text=True, encoding="utf-8",
                       env=scrubbed_env())
    if p.returncode:
        raise RegenError(f"regen recipe failed (rc {p.returncode}): {(p.stdout + p.stderr).strip()[-300:]}")
    git("add", "-A", check=True)
    changed = tree_paths(git, before, git("write-tree")[1])
    now = set(git("ls-files", "-o", "-i", "--exclude-standard")[1].split())
    stray = sorted((changed | (now - ignored)) - set(generated))
    if stray:
        git("reset", "-q", "--hard")
        git("clean", "-fdxq")
        raise RegenError(f"regen recipe changed non-generated files: {stray[:5]}")
    return bool(changed)


def refuse_noop(git, blobs):
    """A resolved conflict whose regenerated file is byte-identical to our side while the other side differed means
    the recipe never regenerated it: refuse (the stack would carry only the tip's copy)."""
    for f, (ours, theirs) in blobs.items():
        if ours and theirs and ours != theirs and git("rev-parse", f":0:{f}")[1] == ours:
            raise RegenError(f"regen recipe left {f} identical to the running tip's copy although the member changed "
                             "it: the recipe did not regenerate it (no-op recipe)")


def merge_member(git, root, generated, head, msg, policy, base):
    """No-ff merge of `head` into the checked-out tip as ONE commit. A conflict confined to `generated` is resolved
    (never hand-merged); the recipe, read from the trusted ref `base`, runs when `policy` is ALWAYS, or RESOLVED and a
    conflict was resolved. A member editing the recipe is refused. Returns (state, info):
    ("conflict", (unmerged files, text)) | ("contained", None) | ("merged", regen), `regen` True when the commit
    carries resolved or regenerated content."""
    refuse_recipe_edit(git, base, head)
    rc, out, err = git("merge", "--no-ff", "--no-commit", head)
    if git("rev-parse", "-q", "--verify", "MERGE_HEAD")[0]:
        return ("contained", None) if not rc else ("conflict", ([], (out + " " + err).strip()[:300]))
    blobs = None
    if rc:
        files = git("diff", "--name-only", "--diff-filter=U")[1].split()
        blobs = resolve_generated(git, generated)
        if blobs is None:
            git("merge", "--abort")
            return "conflict", (files, (out + " " + err).strip()[:300])
    ran = False
    if policy == ALWAYS or (policy == RESOLVED and blobs):
        with trusted_recipe(git, base) as recipe:
            ran = run_recipe(root, generated, git, recipe)
        refuse_noop(git, blobs or {})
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
