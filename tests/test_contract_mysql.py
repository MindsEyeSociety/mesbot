"""MySQL contract tests against a real MySQL 8 (FR-03, FR-04, AC-03).

Needs the CI MySQL service container (see tests/mysql_support.py); on a PC without one these
tests skip with a reason, and the contract-tests job sets MESBOT_REQUIRE_MYSQL=1 so there an
unreachable database is a failure. Every distinct statement in the inventory is executed against
the FR-03 schema; a column or table mismatch between the code and the schema is a database error
and fails the test.
"""
import json
from pathlib import Path

import pytest

import main
import mysql_support

INVENTORY = json.loads(
    (Path(__file__).resolve().parent / "contracts" / "sql_inventory.json").read_text(encoding="utf-8"))


def test_schema_loads_into_mysql_8(mysql_schema):
    cur = mysql_schema.cursor()
    cur.execute("SELECT VERSION()")
    version = cur.fetchone()[0]
    cur.fetchall()
    assert version.startswith("8."), f"contract tests expect MySQL 8, got {version}"
    cur.execute("SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_schema IN (%s, %s)", (mysql_support.BOT_DB, mysql_support.PORTAL_DB))
    present = {(s, t) for s, t in cur.fetchall()}
    cur.close()
    assert present >= set(mysql_support.schema_tables())


@pytest.mark.parametrize("entry", INVENTORY, ids=[e["id"] for e in INVENTORY])
def test_inventory_statement_executes(mysql_schema, entry):
    """Each statement runs without a database error; ``scratch_alter`` entries run on a scratch
    schema that still lacks the column the migration adds."""
    if entry["kind"] == "scratch_alter":
        conn = mysql_support.connect_db(mysql_support.SCRATCH_DB)
        cur = conn.cursor()
        cur.execute("DROP TABLE IF EXISTS server_roles")
        cur.execute("CREATE TABLE server_roles (guild_id BIGINT NOT NULL PRIMARY KEY, role_id BIGINT NOT NULL)")
    else:
        conn = mysql_support.connect_db(mysql_support.BOT_DB)
        cur = conn.cursor()
    try:
        cur.execute(entry["sql"], tuple(entry["params"]) or None)
        if cur.with_rows:
            cur.fetchall()
    finally:
        cur.close()
        conn.close()


def test_server_roles_migration_adds_the_active_column_once(mysql_schema, monkeypatch):
    conn = mysql_support.connect_db(mysql_support.SCRATCH_DB)
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS server_roles")
    cur.execute("CREATE TABLE server_roles (guild_id BIGINT NOT NULL PRIMARY KEY, role_id BIGINT NOT NULL)")
    cur.execute("INSERT INTO server_roles (guild_id, role_id) VALUES (1, 2)")
    cur.close()
    monkeypatch.setattr(main, "get_cursor", conn.cursor)

    assert main._migrate_server_roles_active() is True
    assert main._migrate_server_roles_active() is False

    cur = conn.cursor()
    cur.execute("SELECT active FROM server_roles WHERE guild_id = 1")
    assert cur.fetchone()[0] == 1  # existing rows default to active
    cur.fetchall()
    cur.close()
    conn.close()


def test_a_statement_naming_a_column_the_schema_lacks_is_a_database_error(mysql_schema):
    """Self-test: the contract really is enforced by MySQL (a drifted column is caught)."""
    import mysql.connector
    conn = mysql_support.connect_db(mysql_support.BOT_DB)
    cur = conn.cursor()
    with pytest.raises(mysql.connector.Error):
        cur.execute("SELECT no_such_column FROM server_roles")
    cur.close()
    conn.close()
