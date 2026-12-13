"""stack-land generated-file regeneration (#180): merge a member whose only conflict is a regenerated file, run the
TARGET repo's regen recipe, commit the result. Pure git + one subprocess; `git` is stack-land's scratch-repo runner
(`git(*args) -> (rc, out, err)`), `root` the scratch checkout. Nothing here names a project or a regen command.

Recipe declaration (the one lookup): an executable file at RECIPE_REL in the target repo, run from the repo root. It
must leave the regenerated files (a subset of the generated list) rewritten in the working tree and exit 0.
Missing, not executable, failing, or touching any other file: RegenError, never a silent fallback to deferring."""
import os, subprocess
from pathlib import Path

RECIPE_REL = os.environ.get("STACK_LAND_REGEN_RECIPE", ".stack-land/regen")
NEVER, RESOLVED, ALWAYS = "never", "resolved", "always"   # when merge_member runs the recipe


class RegenError(Exception):
    pass


def recipe_path(root):
    p = Path(root) / RECIPE_REL
    if not p.is_file() or not os.access(p, os.X_OK):
        raise RegenError(f"no regen recipe declared: the target repo must carry an executable {RECIPE_REL} "
                         "(run from the repo root; rewrites the generated files, exits 0)")
    return p


def resolve_generated(git, generated):
    """Take the running tip's side of every unmerged path when ALL of them are generated files (the recipe rewrites
    them next); False, nothing staged, for any hand-written conflict: those are never merged here."""
    files = git("diff", "--name-only", "--diff-filter=U")[1].split()
    if not files or any(f not in generated for f in files):
        return False
    return all(git("checkout", "--ours", "--", f)[0] == 0 and git("add", "--", f)[0] == 0 for f in files)


def run_recipe(root, generated, git):
    """Run the recipe in `root`, stage what it changed. Returns True when it changed a file; RegenError otherwise on
    failure or when it touched anything but the generated files."""
    p = subprocess.run([str(recipe_path(root))], cwd=str(root), capture_output=True, text=True, encoding="utf-8")
    if p.returncode:
        raise RegenError(f"regen recipe failed (rc {p.returncode}): {(p.stdout + p.stderr).strip()[-300:]}")
    dirty = git("diff", "--name-only")[1].split() + git("ls-files", "--others", "--exclude-standard")[1].split()
    stray = [f for f in dirty if f not in generated]
    if stray:
        raise RegenError(f"regen recipe changed non-generated files: {stray[:5]}")
    if dirty:
        git("add", "--", *dirty)
    return bool(dirty)


def merge_member(git, root, generated, head, msg, policy):
    """No-ff merge of `head` into the checked-out tip as ONE commit. A conflict confined to `generated` is resolved
    (never hand-merged); the recipe runs when `policy` is ALWAYS, or RESOLVED and a conflict was resolved.
    Returns (state, info): ("conflict", (unmerged files, text)) | ("contained", None) |
    ("merged", regen) where `regen` is True when the commit carries resolved or regenerated content."""
    rc, out, err = git("merge", "--no-ff", "--no-commit", head)
    if git("rev-parse", "-q", "--verify", "MERGE_HEAD")[0]:
        return ("contained", None) if not rc else ("conflict", ([], (out + " " + err).strip()[:300]))
    resolved = False
    if rc:
        files = git("diff", "--name-only", "--diff-filter=U")[1].split()
        if not resolve_generated(git, generated):
            git("merge", "--abort")
            return "conflict", (files, (out + " " + err).strip()[:300])
        recipe_path(root)          # a generated-only conflict needs the recipe: fail loudly before going on
        resolved = True
    regen = policy == ALWAYS or (policy == RESOLVED and resolved)
    ran = run_recipe(root, generated, git) if regen else False
    git("commit", "-q", "-m", msg, check=True)
    return "merged", resolved or ran


def sync_into_head(git, root, generated, main, head, msg):
    """The sync commit for a member head: ONE merge commit of `main` into `head` (parents head, main -- the shape
    the ledger's clean-merge carry verifies), generated conflicts resolved, recipe run. Returns (state, info) as
    merge_member, with the new commit in `info` instead of the flag when merged."""
    git("checkout", "-q", "-f", "--detach", head, check=True)
    state, info = merge_member(git, root, generated, main, msg, ALWAYS)
    return (state, git("rev-parse", "HEAD")[1]) if state == "merged" else (state, info)


def reached_tree(git, main, sha):
    """The tree main reaches when `sha` is merged into it (what `gh pr merge --merge` produces)."""
    git("checkout", "-q", "-f", "--detach", main, check=True)
    git("merge", "--no-ff", "-q", "-m", "tree probe", sha, check=True)
    return git("rev-parse", "HEAD^{tree}")[1]
