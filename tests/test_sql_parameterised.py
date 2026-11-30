"""Offline guard that SQL is never built by string formatting or concatenation (SEC-03, AC-20).

This mirrors the Semgrep rule in ``tests/semgrep/sql-string-building.yml`` so the same defect
fails here in the unit-tests job as well as in the static-analysis job. Every ``.execute(...)``
call in the repository's own Python files must pass its SQL as a plain string constant (or a
call to ``build_event_attendee_query``, which only joins fixed fragments) with values passed as
parameters. The checker is also run on seeded bad code to show it flags f-strings, ``%``
formatting, ``.format`` and ``+`` concatenation.
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {"tests", ".git", ".venv", "venv", "node_modules", "__pycache__"}
RULE_FILE = ROOT / "tests" / "semgrep" / "sql-string-building.yml"


def _is_dynamic_string(node):
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mod, ast.Add)):
        return True
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format"
            and isinstance(node.func.value, (ast.Constant, ast.JoinedStr))):
        return True
    return False


def findings_in(source, filename="<src>"):
    """(line, description) for each ``execute`` whose SQL is built dynamically."""
    tree = ast.parse(source)
    found = []
    for func in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module))]:
        dynamic_names = set()
        for node in ast.walk(func):
            if isinstance(node, ast.Assign) and _is_dynamic_string(node.value):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        dynamic_names.add(target.id)
        for node in ast.walk(func):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"execute", "executemany"} and node.args):
                arg = node.args[0]
                if _is_dynamic_string(arg):
                    found.append((node.lineno, "SQL built by string formatting/concatenation"))
                elif isinstance(arg, ast.Name) and arg.id in dynamic_names:
                    found.append((node.lineno, f"SQL variable '{arg.id}' built by string formatting"))
    return sorted(set(found))


def repo_python_files():
    for path in ROOT.rglob("*.py"):
        if SKIP_DIRS & set(path.relative_to(ROOT).parts):
            continue
        yield path


def test_no_repository_code_builds_sql_with_string_formatting():
    problems = []
    for path in repo_python_files():
        for line, what in findings_in(path.read_text(encoding="utf-8"), str(path)):
            problems.append(f"{path.relative_to(ROOT)}:{line}: {what}")
    assert problems == [], "\n".join(problems)


@pytest.mark.parametrize("snippet", [
    'cur.execute(f"SELECT * FROM t WHERE id = {uid}")',
    'cur.execute("SELECT * FROM t WHERE id = %s" % uid)',
    'cur.execute("SELECT * FROM t WHERE id = {}".format(uid))',
    'cur.execute("SELECT * FROM " + table)',
    'q = f"SELECT * FROM t WHERE id = {uid}"\ncur.execute(q, ())',
    'def f(cur, uid):\n    query = "SELECT " + uid\n    cur.execute(query)',
])
def test_selftest_string_built_sql_is_flagged(snippet):
    assert findings_in(snippet), snippet


@pytest.mark.parametrize("snippet", [
    'cur.execute("SELECT * FROM t WHERE id = %s", (uid,))',
    'cur.execute("SELECT * FROM t "\n            "WHERE id = %s", (uid,))',
    'cur.execute(build_event_attendee_query("SELECT 1"), (event_id,))',
])
def test_selftest_parameterised_sql_is_not_flagged(snippet):
    assert findings_in(snippet) == []


def test_semgrep_rule_for_string_built_sql_is_checked_in_and_fails_on_error():
    """FR-22: the custom rule exists next to the vendored rulesets and is ERROR severity."""
    text = RULE_FILE.read_text(encoding="utf-8")
    assert "id: mesbot-sql-string-building" in text
    assert "severity: ERROR" in text
    for needle in ("execute(f", ".format(", "% ", "+"):
        assert needle in text, f"rule does not cover {needle!r}"
    assert "nosemgrep" not in text
