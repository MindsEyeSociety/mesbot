"""MySQL contract: the schema file and the SQL-statement inventory (FR-03, FR-04, AC-03).

These checks need no database. They fail when a statement in ``main.py`` or ``server.py`` is
missing from ``tests/contracts/sql_inventory.json`` (so a new query can't ship without being run
against the schema), when an inventory entry is stale, and when the DDL lacks a table or column
the statements use. ``test_contract_mysql.py`` then runs every inventory entry on a real MySQL.
"""
import ast
import json
import re
from pathlib import Path

import pytest

import main
import mysql_support

ROOT = Path(__file__).resolve().parent.parent
INVENTORY = json.loads((ROOT / "tests" / "contracts" / "sql_inventory.json").read_text(encoding="utf-8"))

# FR-03: every table that must be described.
BOT_TABLES = {
    "user_states", "user_authorizations", "server_roles", "server_logging", "server_verification",
    "server_event_roles", "auth_messages", "unauthorized_users", "expired_members", "daily_tasks",
    "banned_users", "unbanned_users",
}
PORTAL_TABLES = {"User", "EventAttendee", "PortalEvent", "ZeffyDonation"}


def normalize(sql):
    return " ".join(sql.split())


def _literal(node):
    return ast.literal_eval(node)


def statements_in(path):
    """Every distinct SQL string passed to ``.execute(...)`` in ``path``, whitespace-normalized.

    Handles string literals and calls to ``build_event_attendee_query`` with literal arguments.
    An argument it can't resolve is reported rather than ignored, so a statement can't hide.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found, unresolved = set(), []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "execute" and node.args):
            continue
        arg = node.args[0]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            found.add(normalize(arg.value))
        elif (isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name)
              and arg.func.id == "build_event_attendee_query"):
            args = [_literal(a) for a in arg.args]
            kwargs = {k.arg: _literal(k.value) for k in arg.keywords}
            found.add(normalize(main.build_event_attendee_query(*args, **kwargs)))
        else:
            unresolved.append(f"{path.name}:{node.lineno}: {ast.unparse(arg)[:80]}")
    return found, unresolved


def all_statements():
    found, unresolved = {}, []
    for name in ("main.py", "server.py"):
        stmts, bad = statements_in(ROOT / name)
        unresolved += bad
        for s in stmts:
            found[s] = name
    return found, unresolved


def test_every_statement_in_main_and_server_can_be_resolved():
    _, unresolved = all_statements()
    assert unresolved == [], "SQL passed to execute() that the inventory can't resolve: " + "; ".join(unresolved)


def test_no_statement_is_missing_from_the_inventory():
    found, _ = all_statements()
    inventoried = {normalize(e["sql"]) for e in INVENTORY}
    missing = sorted((f, s) for s, f in found.items() if s not in inventoried)
    assert missing == [], "statements with no inventory entry (add them to sql_inventory.json): " + "; ".join(
        f"{f}: {s[:100]}" for f, s in missing)


def test_no_inventory_entry_is_stale():
    found, _ = all_statements()
    stale = [e["id"] for e in INVENTORY if normalize(e["sql"]) not in found]
    assert stale == [], f"inventory entries that match no statement in main.py/server.py: {stale}"


def test_inventory_entries_name_the_right_file_and_have_unique_ids():
    found, _ = all_statements()
    ids = [e["id"] for e in INVENTORY]
    assert len(ids) == len(set(ids))
    wrong = [e["id"] for e in INVENTORY if found.get(normalize(e["sql"])) not in (None, e["file"])]
    assert wrong == []


def test_inventory_entries_are_distinct_statements():
    sqls = [normalize(e["sql"]) for e in INVENTORY]
    assert len(sqls) == len(set(sqls))


def test_every_inventory_entry_maps_to_the_test_that_runs_it():
    """FR-04: the inventory maps each statement to the test that executes it."""
    source = (ROOT / "tests" / "test_contract_mysql.py").read_text(encoding="utf-8")
    assert "def test_inventory_statement_executes(" in source
    kinds = {e["kind"] for e in INVENTORY}
    assert kinds <= {"run", "scratch_alter"}
    # every id is exercised by the single parametrized test, and parametrization uses all ids
    assert "INVENTORY" in source and "ids=[e[\"id\"] for e in INVENTORY]" in source


@pytest.mark.parametrize("entry", INVENTORY, ids=[e["id"] for e in INVENTORY])
def test_inventory_parameter_count_matches_placeholders(entry):
    placeholders = len(re.findall(r"(?<!%)%s", entry["sql"]))
    assert placeholders == len(entry["params"]), entry["id"]


def test_schema_describes_every_mesbot_and_portal_table():
    tables = mysql_support.schema_tables()
    assert {t for d, t in tables if d == mysql_support.BOT_DB} >= BOT_TABLES
    assert {t for d, t in tables if d == mysql_support.PORTAL_DB} >= PORTAL_TABLES


def test_schema_has_the_columns_the_statements_use():
    ddl = " ".join(mysql_support.schema_statements())
    needed = {
        "user_states": ["state", "user_id", "guild_id", "timestamp"],
        "user_authorizations": ["discord_user_id", "last_authorized", "access_token"],
        "server_roles": ["guild_id", "role_id", "active"],
        "server_logging": ["guild_id", "channel_id"],
        "server_verification": ["guild_id", "channel_id"],
        "server_event_roles": ["guild_id", "event_id", "role_id"],
        "auth_messages": ["state", "message_id", "timestamp"],
        "unauthorized_users": ["user_id", "guild_id", "notified_at"],
        "expired_members": ["discord_user_id", "membership_number", "membership_expiration", "recorded_at"],
        "daily_tasks": ["task_name", "last_run_date"],
        "banned_users": ["user_id"],
        "unbanned_users": ["user_id"],
    }
    stmts = {m.group(2): s for s in mysql_support.schema_statements()
             if (m := re.match(r"CREATE TABLE\s+(?:`([^`]+)`\.)?(\w+)", s))}
    for table, cols in needed.items():
        for col in cols:
            assert re.search(rf"\b{col}\b", stmts[table]), f"{table}.{col} missing from the schema"
    portal_needed = {
        "User": ["id", "emailAddress", "firstName", "lastName", "nickname", "membershipNumber",
                 "membershipExpiration", "membershipType"],
        "EventAttendee": ["event_id", "user_id", "membershipNumberSubmitted"],
        "PortalEvent": ["id", "name", "zeffyTicketingId"],
        "ZeffyDonation": ["email", "status", "ticketing_id"],
    }
    for table, cols in portal_needed.items():
        for col in cols:
            assert re.search(rf"\b{col}\b", stmts[table]), f"mes-portal.{table}.{col} missing"
    assert ddl


# ----------------------------------------------------------------------------- self-test (AC-03)

def test_inventory_check_catches_a_statement_that_is_not_inventoried(tmp_path):
    """A new statement in main.py/server.py that has no inventory entry must be detected."""
    src = tmp_path / "extra.py"
    src.write_text('def f(cur):\n    cur.execute("SELECT brand_new FROM never_inventoried WHERE x = %s", (1,))\n',
                   encoding="utf-8")
    found, _ = statements_in(src)
    inventoried = {normalize(e["sql"]) for e in INVENTORY}
    assert found - inventoried == {"SELECT brand_new FROM never_inventoried WHERE x = %s"}
