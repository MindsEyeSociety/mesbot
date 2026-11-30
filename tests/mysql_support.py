"""Helpers for tests that need a real MySQL 8 (contract and integration tests).

Where the server comes from
---------------------------
CI runs a MySQL 8 service container. The tests find it at ``MESBOT_TEST_MYSQL_HOST`` (default
``127.0.0.1``), ``MESBOT_TEST_MYSQL_PORT`` (default ``3306``) as ``MESBOT_TEST_MYSQL_USER``
(default ``root``). The password is ``MESBOT_TEST_MYSQL_PASSWORD``; when that is unset a short
list of throwaway service-container passwords is tried. Nothing here can reach a production
database: the tests only ever create and drop the ``mesbot_test``, ``mesbot_migrate_test`` and
``mes-portal`` schemas on that server.

Skip or fail
------------
A PC without MySQL skips these tests with a reason. A CI job that must have the database sets
``MESBOT_REQUIRE_MYSQL=1``; there an unreachable server is a failure, never a silent skip, and
the helper waits for the container to become ready.
"""
import os
import re
import socket
import time
from pathlib import Path

import mysql.connector
import pytest

BOT_DB = "mesbot_test"
SCRATCH_DB = "mesbot_migrate_test"
PORTAL_DB = "mes-portal"

SCHEMA_PATH = Path(__file__).resolve().parent / "contracts" / "mysql_schema.sql"
_CANDIDATE_PASSWORDS = ["root", "", "mesbot", "password", "test"]
_READY_TIMEOUT = 120

_server = {"conn": None}


def required() -> bool:
    return os.environ.get("MESBOT_REQUIRE_MYSQL") == "1"


def real_connect(**kwargs):
    """The genuine ``mysql.connector.connect`` (conftest replaces the public one with a mock)."""
    connect = getattr(mysql.connector, "_mesbot_real_connect", mysql.connector.connect)
    return connect(**kwargs)


def settings():
    password = os.environ.get("MESBOT_TEST_MYSQL_PASSWORD")
    return {
        "host": os.environ.get("MESBOT_TEST_MYSQL_HOST", "127.0.0.1"),
        "port": int(os.environ.get("MESBOT_TEST_MYSQL_PORT", "3306")),
        "user": os.environ.get("MESBOT_TEST_MYSQL_USER", "root"),
        "passwords": [password] if password is not None else _CANDIDATE_PASSWORDS,
    }


def _port_open(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _try_connect(cfg):
    last = None
    for password in cfg["passwords"]:
        try:
            return real_connect(host=cfg["host"], port=cfg["port"], user=cfg["user"],
                                password=password, autocommit=True, connection_timeout=10)
        except mysql.connector.Error as exc:
            last = exc
    raise last


def server_connection():
    """Return a cached admin connection to the test MySQL, or skip / fail when there is none."""
    conn = _server["conn"]
    if conn is not None:
        try:
            conn.ping(reconnect=True, attempts=2, delay=1)
            return conn
        except mysql.connector.Error:
            _server["conn"] = None
    cfg = settings()
    deadline = time.monotonic() + (_READY_TIMEOUT if required() else 0)
    last = None
    while True:
        if _port_open(cfg["host"], cfg["port"]):
            try:
                _server["conn"] = _try_connect(cfg)
                return _server["conn"]
            except mysql.connector.Error as exc:
                last = exc
        if time.monotonic() >= deadline:
            break
        time.sleep(2)
    reason = (f"no MySQL 8 reachable at {cfg['host']}:{cfg['port']} "
              f"(MESBOT_TEST_MYSQL_* not set up; CI service container only)"
              + (f": {last}" if last else ""))
    if required():
        pytest.fail("MESBOT_REQUIRE_MYSQL=1 but " + reason, pytrace=False)
    pytest.skip(reason)


def schema_statements():
    """The FR-03 DDL as a list of single statements."""
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--"))
    return [s.strip() for s in re.split(r";\s*(?:\n|$)", text) if s.strip()]


def schema_tables():
    """(database, table) pairs the DDL creates; the portal tables are qualified."""
    tables = []
    for stmt in schema_statements():
        m = re.match(r"CREATE TABLE\s+(?:`([^`]+)`\.)?(\w+)", stmt, re.I)
        tables.append((m.group(1) or BOT_DB, m.group(2)))
    return tables


def load_schema(conn):
    """Drop and recreate the bot and portal databases, then load the FR-03 DDL into them."""
    cur = conn.cursor()
    for db in (BOT_DB, SCRATCH_DB, PORTAL_DB):
        cur.execute(f"DROP DATABASE IF EXISTS `{db}`")
    for db in (BOT_DB, SCRATCH_DB, PORTAL_DB):
        cur.execute(f"CREATE DATABASE `{db}` CHARACTER SET utf8mb4")
    cur.execute(f"USE `{BOT_DB}`")
    for stmt in schema_statements():
        cur.execute(stmt)
    cur.close()


def connect_db(database=BOT_DB):
    """A fresh autocommit connection to ``database`` using the discovered server settings."""
    server_connection()  # skips / fails with the right reason when unreachable
    cfg = settings()
    last = None
    for password in cfg["passwords"]:
        try:
            return real_connect(host=cfg["host"], port=cfg["port"], user=cfg["user"],
                                password=password, database=database, autocommit=True)
        except mysql.connector.Error as exc:
            last = exc
    raise last


def reset_tables(conn):
    """Empty every table in the schema (keeps the schema itself)."""
    cur = conn.cursor()
    cur.execute("SET FOREIGN_KEY_CHECKS = 0")
    for db, table in schema_tables():
        cur.execute(f"TRUNCATE TABLE `{db}`.`{table}`")
    cur.execute("SET FOREIGN_KEY_CHECKS = 1")
    cur.close()
