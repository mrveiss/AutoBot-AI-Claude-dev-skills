#!/usr/bin/env python3
"""Pre-commit guard (#98): added lines <= 120 chars; new/changed Python functions in scripts/ <= 30 lines.

The function rule is a RATCHET: function-length-baseline.json ({path: {function name: length}}) lists the functions that
were already over 30 lines when the rule was introduced. A listed function may be touched but must not grow past its
baseline length; every other function must be <= 30. Never raise a number in the baseline: shrink the function, then
lower or delete its entry. The ratchet is enforced: a staged baseline whose value exceeds the HEAD blob's, or that adds
an entry HEAD does not have, is refused.
The staged blob (`git show :path`) is measured, not the working tree; the baseline itself is read from the index
(fallback HEAD), so an unstaged raise bypasses nothing. The baseline is keyed by bare function name per file: two
functions sharing a name share one allowance, which can only over-permit that listed name, never a new one
(fails safe)."""
import ast, json, re, subprocess, sys
from pathlib import Path

MAX_LINE, MAX_FUNC = 120, 30
BASELINE = Path(__file__).with_name("function-length-baseline.json")
BASELINE_REL = "scripts/precommit/function-length-baseline.json"
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")


def added_lines():
    """{path: {line number: text}} of lines added in the staged diff."""
    out = subprocess.run(["git", "diff", "--cached", "-U0", "--no-color", "--diff-filter=ACM"],
                         capture_output=True, text=True, encoding="utf-8").stdout
    res, path, ln = {}, None, 0
    for line in out.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif m := HUNK.match(line):
            ln = int(m.group(1))
        elif path and line.startswith("+"):
            res.setdefault(path, {})[ln] = line[1:]
            ln += 1
    return res


def long_lines(added):
    return [f"{p}:{n}: {len(t)} chars > {MAX_LINE}"
            for p, d in added.items() for n, t in d.items() if len(t) > MAX_LINE]


def is_python(path):
    if path.endswith(".py"):
        return True
    try:
        with open(path, encoding="utf-8") as fh:
            first = fh.readline()
    except (OSError, UnicodeDecodeError):
        return False
    return first.startswith("#!") and "python" in first


def staged_source(path):
    r = subprocess.run(["git", "show", f":{path}"], capture_output=True, text=True, encoding="utf-8")
    return r.stdout if r.returncode == 0 else None


def load_baseline():
    """The ratchet baseline from the index (an unstaged working-tree raise must not count), else HEAD, else the file."""
    for spec in (f":{BASELINE_REL}", f"HEAD:{BASELINE_REL}"):
        r = subprocess.run(["git", "show", spec], capture_output=True, text=True, encoding="utf-8")
        if r.returncode == 0:
            return json.loads(r.stdout)
    return json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}


def long_functions(path, touched, baseline=None, source=None):
    source = staged_source(path) if source is None else source
    try:
        tree = ast.parse(source or "")
    except SyntaxError:
        return []
    allowed = (baseline if baseline is not None else load_baseline()).get(path, {})
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            size = node.end_lineno - node.lineno + 1
            hit = any(n in touched for n in range(node.lineno, node.end_lineno + 1))
            if size > max(MAX_FUNC, allowed.get(node.name, 0)) and hit:
                bad.append(f"{path}:{node.lineno}: {node.name} is {size} lines > "
                           f"{max(MAX_FUNC, allowed.get(node.name, 0))}")
    return bad


def baseline_problems(staged, head):
    """Entries of the staged baseline text that are new or larger than in the HEAD text (None head = file is new)."""
    try:
        new = json.loads(staged)
    except ValueError:
        return [f"{BASELINE_REL}: not valid JSON"]
    if head is None:
        return []
    old = json.loads(head)
    return [f"{BASELINE_REL}: {path}::{fn} {'is new' if fn not in old.get(path, {}) else 'raised to ' + str(n)}"
            f" (a baseline only ratchets down: shrink the function)"
            for path, fns in new.items() for fn, n in fns.items()
            if n > old.get(path, {}).get(fn, 0)]


def staged_baseline_problems():
    staged = staged_source(BASELINE_REL)
    if staged is None:
        return []
    r = subprocess.run(["git", "show", f"HEAD:{BASELINE_REL}"], capture_output=True, text=True, encoding="utf-8")
    return baseline_problems(staged, r.stdout if r.returncode == 0 else None)


def main():
    added = added_lines()
    problems = long_lines(added) + staged_baseline_problems()
    for path, lines in added.items():
        if path.startswith("scripts/") and "/tests/" not in path and is_python(path):
            problems += long_functions(path, set(lines))
    print("\n".join(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
