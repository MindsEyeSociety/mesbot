<<<<<<< HEAD
"""MySQL contract tests (FR-03, FR-04, AC-03).

Every distinct SQL statement in ``main.py`` and ``server.py`` is run against a real MySQL that has
the FR-03 schema (``tests/contracts/mysql_schema.sql``) loaded. The inventory tests need no
database and check that the inventory and the code agree. The execution tests need the CI MySQL
service container and skip, with a reason, when ``MESBOT_TEST_MYSQL_HOST`` is not set.
"""
import re

import pytest

import support_db
import support_sql

pytestmark = pytest.mark.contract

REQUIRES_MYSQL = pytest.mark.skipif(
    not support_db.mysql_configured(),
    reason="needs the MySQL service container (set MESBOT_TEST_MYSQL_HOST); runs in the contract-tests CI job",
)

OWN_TABLES = {
    "user_states", "user_authorizations", "server_roles", "server_logging", "server_verification",
    "server_event_roles", "auth_messages", "unauthorized_users", "expired_members", "daily_tasks",
    "banned_users", "unbanned_users",
}
PORTAL_TABLES = {"User", "EventAttendee", "PortalEvent", "ZeffyDonation"}


# --- no database needed ------------------------------------------------------------------------

def test_inventory_covers_every_statement_in_the_code():
    """AC-03: a statement in main.py or server.py that is missing from the inventory fails."""
    in_code = set(support_sql.extract_statements())
    in_inventory = {e["sql"] for e in support_sql.INVENTORY}
    missing = sorted(in_code - in_inventory)
    assert not missing, "statements not in the FR-04 inventory:\n" + "\n".join(missing)


def test_inventory_has_no_stale_entries():
    in_code = set(support_sql.extract_statements())
    stale = sorted(e["sql"] for e in support_sql.INVENTORY if e["sql"] not in in_code)
    assert not stale, "inventory entries no longer in the code:\n" + "\n".join(stale)


def test_inventory_entries_are_unique_and_name_their_test():
    sqls = [e["sql"] for e in support_sql.INVENTORY]
    assert len(sqls) == len(set(sqls))
    for e in support_sql.INVENTORY:
        assert e["test"].startswith("tests/test_contract_mysql.py::")


def test_inventory_detects_a_new_statement(tmp_path, monkeypatch):
    """AC-03 self-test: an execute() call added to the code but not the inventory is reported."""
    (tmp_path / "main.py").write_text(
        (support_sql.ROOT / "main.py").read_text(encoding="utf-8")
        + '\n\ndef _added(cursor):\n    cursor.execute("SELECT 1 FROM brand_new_table")\n',
        encoding="utf-8")
    (tmp_path / "server.py").write_text((support_sql.ROOT / "server.py").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(support_sql, "ROOT", tmp_path)
    in_code = set(support_sql.extract_statements())
    assert "SELECT 1 FROM brand_new_table" in in_code - {e["sql"] for e in support_sql.INVENTORY}


def test_unreadable_sql_is_not_silently_skipped(tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("def f(cursor, q):\n    cursor.execute(q)\n")
    (tmp_path / "server.py").write_text("")
    monkeypatch.setattr(support_sql, "ROOT", tmp_path)
    with pytest.raises(ValueError):
        support_sql.extract_statements()


def test_schema_file_defines_every_required_table():
    """FR-03: own tables plus the four mes-portal tables."""
    ddl = "\n".join(support_db.schema_statements())
    for t in OWN_TABLES:
        assert re.search(rf"CREATE TABLE {t}\b", ddl), t
    for t in PORTAL_TABLES:
        assert re.search(rf"CREATE TABLE `mes-portal`\.{t}\b", ddl), t


def test_every_table_the_code_names_is_in_the_schema():
    """Every table in an inventory statement is declared in the FR-03 schema."""
    ddl = "\n".join(support_db.schema_statements())
    declared = set(re.findall(r"CREATE TABLE (?:IF NOT EXISTS )?(?:`mes-portal`\.)?(\w+)", ddl))
    used = set()
    for e in support_sql.INVENTORY:
        sql = e["sql"]
        used |= set(re.findall(r"\b(?:FROM|JOIN)\s+(?:`mes-portal`\.)?([A-Za-z_]+)", sql))
        used |= set(re.findall(r"^(?:INSERT INTO|UPDATE)\s+([A-Za-z_]+)", sql))
        used |= set(re.findall(r"\bTABLE\s+(?:IF NOT EXISTS\s+)?([A-Za-z_]+)", sql))
    used -= {"information_schema"}
    assert not (used - declared), used - declared


# --- real MySQL --------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def db():
    cnx = support_db.connect_real()
    support_db.load_schema(cnx)
    yield cnx
    cnx.close()


@REQUIRES_MYSQL
def test_schema_loads_into_mysql(db):
    names = support_db.table_names(db)
    assert OWN_TABLES <= names
    cur = db.cursor()
    cur.execute("SHOW TABLES FROM `mes-portal`")
    assert PORTAL_TABLES <= {r[0] for r in cur.fetchall()}
    cur.close()


@REQUIRES_MYSQL
@pytest.mark.parametrize("entry", support_sql.INVENTORY, ids=[f"stmt{i:02d}" for i in range(len(support_sql.INVENTORY))])
def test_inventory_statement_executes(db, entry):
    """AC-03: every statement in the inventory runs without a database error."""
    cur = db.cursor()
    try:
        for s in entry["setup"]:
            cur.execute(s)
        cur.execute(entry["sql"], entry["params"])
=======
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
>>>>>>> 6856d03be7a08ade9c5786f43c86fa02265e4d15
        if cur.with_rows:
            cur.fetchall()
    finally:
        cur.close()
<<<<<<< HEAD
        if entry["setup"]:
            support_db.load_schema(db)


@REQUIRES_MYSQL
def test_server_roles_migration_adds_the_active_column(db):
    """The ALTER in the inventory leaves server_roles with an `active` column, default TRUE."""
    cur = db.cursor()
    cur.execute("ALTER TABLE server_roles DROP COLUMN active")
    cur.execute("INSERT INTO server_roles (guild_id, role_id) VALUES (1, 2)")
    cur.execute("ALTER TABLE server_roles ADD COLUMN active BOOLEAN NOT NULL DEFAULT TRUE")
    cur.execute("SELECT active FROM server_roles WHERE guild_id = 1")
    assert cur.fetchone()[0] == 1
    cur.close()
    support_db.load_schema(db)


@REQUIRES_MYSQL
def test_upserts_are_idempotent_on_the_schema_keys(db):
    """The ON DUPLICATE KEY statements depend on the primary keys declared in FR-03."""
    cur = db.cursor()
    ins = next(e for e in support_sql.INVENTORY if e["sql"].startswith("INSERT INTO user_authorizations"))
    cur.execute(ins["sql"], ins["params"])
    cur.execute(ins["sql"], ins["params"])
    cur.execute("SELECT COUNT(*) FROM user_authorizations")
    assert cur.fetchone()[0] == 1
    cur.close()
    support_db.load_schema(db)
=======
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
>>>>>>> 6856d03be7a08ade9c5786f43c86fa02265e4d15
