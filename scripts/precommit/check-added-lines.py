#!/usr/bin/env python3
"""Pre-commit guard (#98): added lines <= 120 chars; new/changed Python functions in scripts/ <= 30 lines."""
import ast, re, subprocess, sys

MAX_LINE, MAX_FUNC = 120, 30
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
            return fh.readline().startswith("#!") and "python" in fh.readline()
    except (OSError, UnicodeDecodeError):
        return False


def long_functions(path, touched):
    try:
        tree = ast.parse(open(path, encoding="utf-8").read())
    except (OSError, SyntaxError, UnicodeDecodeError):
        return []
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            span = range(node.lineno, node.end_lineno + 1)
            size = node.end_lineno - node.lineno + 1
            if size > MAX_FUNC and any(n in touched for n in span):
                bad.append(f"{path}:{node.lineno}: {node.name} is {size} lines > {MAX_FUNC}")
    return bad


def main():
    added = added_lines()
    problems = long_lines(added)
    for path, lines in added.items():
        if path.startswith("scripts/") and "/tests/" not in path and is_python(path):
            problems += long_functions(path, set(lines))
    print("\n".join(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
