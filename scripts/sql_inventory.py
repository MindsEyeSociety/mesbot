"""List every distinct SQL statement mesbot issues, and keep docs/contracts/sql-inventory.json in step.

The MySQL contract tests (F-005 FR-04) run each statement in the inventory against a real
MySQL loaded with docs/contracts/mysql-schema.sql, and fail when the code issues a statement
the inventory doesn't list. Reading the statements out of the source with ``ast`` (rather
than importing the modules) needs no database, no Discord token and no third-party package.

A statement is the first argument of a ``<cursor>.execute(...)`` call. It must be a string
literal, or a call to ``build_event_attendee_query`` with literal arguments; that helper is
evaluated from its own source so the inventory holds the exact SQL it produces. Anything
else (an f-string, concatenation, ``%`` or ``.format`` formatting, a variable) is reported as
dynamic SQL and makes the run fail, because it cannot be inventoried and is the pattern the
static-analysis rule forbids (F-005 SEC-03).

Each statement's id is the first 12 hex digits of the SHA-256 of its whitespace-normalised
text, so it stays the same when code moves and changes when the SQL changes.

Run from the repo root:

    python scripts/sql_inventory.py            # check: exit 1 if the inventory is stale
    python scripts/sql_inventory.py --write    # regenerate the inventory

Commit the regenerated file with the change that altered the SQL.
"""

import argparse
import ast
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ("main.py", "server.py")
INVENTORY = ROOT / "docs" / "contracts" / "sql-inventory.json"
QUERY_BUILDER = "build_event_attendee_query"


class DynamicSQLError(ValueError):
    """An ``execute`` call whose SQL is not a literal the inventory can record."""


def normalise(sql):
    """Collapse all whitespace runs to one space and trim, so layout changes don't matter."""
    return " ".join(sql.split())


def statement_id(sql):
    """Return the stable id of a normalised statement."""
    return hashlib.sha256(normalise(sql).encode("utf-8")).hexdigest()[:12]


def _load_query_builder(tree):
    """Return a function that renders ``build_event_attendee_query`` from the module's own AST.

    The builder's body must stay a single ``return f"..."`` whose placeholders are its own
    parameters or module-level string constants; the f-string is rendered from the AST (no
    code is executed), so the inventory holds exactly the SQL the running bot would build.
    Returns None when the module has no builder.
    """
    constants = {}
    function = None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == QUERY_BUILDER:
            function = node
        elif (isinstance(node, ast.Assign) and len(node.targets) == 1
              and isinstance(node.targets[0], ast.Name)
              and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
            constants[node.targets[0].id] = node.value.value
    if function is None:
        return None

    returns = [n for n in function.body if isinstance(n, ast.Return)]
    if len(returns) != 1 or not isinstance(returns[0].value, ast.JoinedStr):
        raise DynamicSQLError(f"{QUERY_BUILDER} no longer returns a single f-string; update sql_inventory.py")
    template = returns[0].value
    names = [a.arg for a in function.args.args]
    defaults = dict(zip(names[len(names) - len(function.args.defaults):],
                        (ast.literal_eval(d) for d in function.args.defaults)))

    def render(*args, **kwargs):
        values = {**constants, **defaults, **dict(zip(names, args)), **kwargs}
        parts = []
        for piece in template.values:
            if isinstance(piece, ast.Constant):
                parts.append(piece.value)
            elif (isinstance(piece, ast.FormattedValue) and isinstance(piece.value, ast.Name)
                  and piece.value.id in values and piece.format_spec is None and piece.conversion == -1):
                parts.append(str(values[piece.value.id]))
            else:
                raise DynamicSQLError(f"{QUERY_BUILDER} has a placeholder sql_inventory.py can't render")
        return "".join(parts)

    return render


def _enclosing_functions(tree):
    """Map each ``execute`` call node to the qualified name of the function that contains it."""
    owners = {}

    def visit(node, scope):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit(child, scope + [child.name])
            else:
                if isinstance(child, ast.Call):
                    owners[child] = ".".join(scope) or "<module>"
                visit(child, scope)

    visit(tree, [])
    return owners


def _sql_of(arg, builder, where):
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    if (isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id == QUERY_BUILDER
            and builder is not None):
        try:
            args = [ast.literal_eval(a) for a in arg.args]
            kwargs = {k.arg: ast.literal_eval(k.value) for k in arg.keywords}
        except ValueError:
            raise DynamicSQLError(f"{where}: {QUERY_BUILDER} called with non-literal arguments") from None
        return builder(*args, **kwargs)
    raise DynamicSQLError(f"{where}: execute() SQL is not a string literal ({type(arg).__name__})")


def extract_statements(paths=SOURCES, root=ROOT):
    """Return the inventory entries for every distinct SQL statement in ``paths``.

    @param paths: Source files relative to ``root``.
    @param root: Repository root.
    @return A list of ``{"id", "sql", "locations"}`` dicts sorted by id, where ``sql`` is the
        normalised statement and ``locations`` lists ``"file:function"`` for every call site.
    @throws DynamicSQLError if any ``execute`` call's SQL is not a literal.

    Example: ``extract_statements()[0]["locations"]`` -> ``["main.py:MyClient.on_message"]``
    """
    found = {}
    for rel in paths:
        source = (Path(root) / rel).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel)
        builder = _load_query_builder(tree)
        owners = _enclosing_functions(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "execute" and node.args):
                continue
            where = f"{rel}:{node.lineno}"
            sql = normalise(_sql_of(node.args[0], builder, where))
            entry = found.setdefault(statement_id(sql), {"id": statement_id(sql), "sql": sql, "locations": []})
            location = f"{rel}:{owners.get(node, '<module>')}"
            if location not in entry["locations"]:
                entry["locations"].append(location)
    return sorted(found.values(), key=lambda e: e["id"])


def render(statements):
    """Return the inventory file text for ``statements``."""
    document = {
        "description": ("Every distinct SQL statement main.py and server.py issue (F-005 FR-04). "
                        "Generated by scripts/sql_inventory.py; don't edit by hand."),
        "schema": "docs/contracts/mysql-schema.sql",
        "statements": statements,
    }
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def main(argv=None):
    """Check (default) or rewrite the inventory; return the process exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="regenerate the inventory file")
    args = parser.parse_args(argv)
    try:
        text = render(extract_statements())
    except DynamicSQLError as e:
        print(f"dynamic SQL: {e}", file=sys.stderr)
        return 1
    if args.write:
        INVENTORY.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {INVENTORY.relative_to(ROOT)}")
        return 0
    current = INVENTORY.read_text(encoding="utf-8") if INVENTORY.exists() else ""
    if current != text:
        print(f"{INVENTORY.relative_to(ROOT)} is stale; run: python scripts/sql_inventory.py --write",
              file=sys.stderr)
        return 1
    print(f"{INVENTORY.relative_to(ROOT)} is up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
