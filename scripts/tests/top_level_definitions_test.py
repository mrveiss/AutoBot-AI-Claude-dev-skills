"""A long script that defines a top-level name twice keeps the later definition for every caller (#363): stack-land's
second, lower-casing `def pr_files` replaced the in-flight overlap check's reader, so a shared path with a capital
letter never matched. Pure: parses the sources, loads and runs nothing."""
import ast, collections, unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
GUARDED = ("stack-land", "pr-coordinator", "landing-loop")
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

SYNTHETIC = '''\
def a():
    return 1


class B:
    def a(self):
        return 2


async def a():
    return 3


def B():
    return 4
'''


def duplicate_definitions(source):
    """{name: [line, ...]} of each function or class name that `source` defines more than once at its top level."""
    lines = collections.defaultdict(list)
    for node in ast.parse(source).body:
        if isinstance(node, DEFINITIONS):
            lines[node.name].append(node.lineno)
    return {name: at for name, at in lines.items() if len(at) > 1}


class OneDefinitionPerName(unittest.TestCase):
    def test_no_guarded_script_defines_a_top_level_name_twice(self):
        for name in GUARDED:
            with self.subTest(script=name):
                self.assertEqual(duplicate_definitions((SCRIPTS / name).read_text(encoding="utf-8")), {},
                                 f"scripts/{name}, name: lines; the later definition replaces the earlier one")

    def test_a_duplicate_is_found_at_every_line_and_a_method_is_not_one(self):
        self.assertEqual(duplicate_definitions(SYNTHETIC), {"a": [1, 10], "B": [5, 14]})
        self.assertEqual(duplicate_definitions("def a():\n    pass\n\n\ndef b():\n    pass\n"), {})


if __name__ == "__main__":
    unittest.main()
