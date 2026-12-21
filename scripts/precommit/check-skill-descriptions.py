#!/usr/bin/env python3
"""Pre-commit lint for skill frontmatter descriptions (#254).

Checks every plugins/*/skills/*/SKILL.md: description present, at most MAX_DESC chars,
a trigger clause ("Use ..." / "use when"), and a SKILL.md line budget of MAX_LINES.
Exits 1 with one line per violation.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAX_DESC = 600
MAX_LINES = 150
TRIGGER = re.compile(r"(^use\b|\buse (when|for|to|before|after|immediately)\b)", re.IGNORECASE)


def description(text):
    """The frontmatter `description:` value (single line or folded), or None."""
    m = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
    if not m:
        return None
    lines = m.group(1).split("\n")
    for i, line in enumerate(lines):
        if line.startswith("description:"):
            val = [line[len("description:"):].strip()]
            val += [x.strip() for x in lines[i + 1:] if x.startswith((" ", "\t"))]
            return " ".join(v for v in val if v and v not in (">", "|")).strip("\"'")
    return None


def problems(path, text):
    """Violation strings for one SKILL.md."""
    desc = description(text)
    if not desc:
        return [f"{path}: no frontmatter description"]
    out = []
    if len(desc) > MAX_DESC:
        out.append(f"{path}: description {len(desc)} chars > {MAX_DESC}")
    if not TRIGGER.search(desc):
        out.append(f"{path}: description has no trigger clause (start with 'Use ...' or say 'use when')")
    n = len(text.splitlines())
    if n > MAX_LINES:
        out.append(f"{path}: SKILL.md {n} lines > {MAX_LINES}")
    return out


def main(root=ROOT):
    found = []
    for p in sorted(Path(root).glob("plugins/*/skills/*/SKILL.md")):
        found += problems(p.relative_to(root), p.read_text(encoding="utf-8"))
    print("\n".join(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
