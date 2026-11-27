"""Real-MySQL helpers for the contract and integration tests (FR-04, FR-07).

The suite's ``conftest`` replaces ``mysql.connector.connect`` with a mock so the unit tests never
touch a database. These helpers therefore build connections from the real driver class directly.

The database is a CI service container (spec section 2). Its location comes from the environment:
``MESBOT_TEST_MYSQL_HOST`` (required; without it the MySQL-backed tests skip), and optionally
``MESBOT_TEST_MYSQL_PORT`` (3306), ``MESBOT_TEST_MYSQL_USER`` (root), ``MESBOT_TEST_MYSQL_PASSWORD``
and ``MESBOT_TEST_MYSQL_DATABASE`` (mesbot_test). The values are throwaway test credentials (SEC-01).
"""
import os
import time
from pathlib import Path

from mysql.connector.connection import MySQLConnection
import mysql.connector

SCHEMA_PATH = Path(__file__).resolve().parent / "contracts" / "mysql_schema.sql"
READY_TIMEOUT_SECONDS = 90


def mysql_configured():
    return bool(os.environ.get("MESBOT_TEST_MYSQL_HOST"))


def _config(database=None):
    cfg = {
        "host": os.environ["MESBOT_TEST_MYSQL_HOST"],
        "port": int(os.environ.get("MESBOT_TEST_MYSQL_PORT", "3306")),
        "user": os.environ.get("MESBOT_TEST_MYSQL_USER", "root"),
        "password": os.environ.get("MESBOT_TEST_MYSQL_PASSWORD", ""),
        "autocommit": True,
    }
    if database:
        cfg["database"] = database
    return cfg


def connect_real(wait=True):
    """Open a real connection to the test database, waiting for a slow-starting container.

    Edge case in the spec (section 6): the service container may be slow to start, so retry until
    it answers instead of failing intermittently.
    """
    db_name = os.environ.get("MESBOT_TEST_MYSQL_DATABASE", "mesbot_test")
    deadline = time.monotonic() + (READY_TIMEOUT_SECONDS if wait else 0)
    last = None
    while True:
        try:
            root = MySQLConnection(**_config())
            cur = root.cursor()
            cur.execute(f"CREATE DATABASE IF NOT EXISTS `{db_name}`")
            cur.close()
            root.close()
            return MySQLConnection(**_config(db_name))
        except mysql.connector.Error as e:  # not ready yet
            last = e
            if time.monotonic() >= deadline:
                raise last
            time.sleep(2)


def schema_statements():
    """Split the FR-03 DDL file into single statements."""
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if not ln.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def load_schema(cnx):
    """(Re)create every table in the FR-03 schema, leaving them empty."""
    cur = cnx.cursor()
    for stmt in schema_statements():
        cur.execute(stmt)
    cur.close()


def table_names(cnx):
    cur = cnx.cursor()
    cur.execute("SHOW TABLES")
    names = {r[0] for r in cur.fetchall()}
    cur.close()
    return names
