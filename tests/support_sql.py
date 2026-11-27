"""SQL statement extraction and the FR-04 inventory.

``extract_statements`` reads ``main.py`` and ``server.py`` as syntax trees and returns every
distinct SQL text passed to ``cursor.execute``. ``INVENTORY`` maps each of those statements to the
parameters used to run it against a real MySQL and to the test that runs it. A statement in the
code that is missing from ``INVENTORY`` fails the inventory test (AC-03), and so does an inventory
entry that no longer matches any statement.
"""
import ast
import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ("main.py", "server.py")

RUNNER = "tests/test_contract_mysql.py::test_inventory_statement_executes"

G, U, R, CH, EV = 1001, 2001, 3001, 4001, 5
DT = datetime.datetime(2026, 1, 1, 12, 0, 0)
D = datetime.date(2026, 1, 1)
ST = "state-1"
MN = "US0000000001"


def normalize(sql):
    return " ".join(sql.split())


def _literal(node):
    return ast.literal_eval(node)


def extract_statements():
    """Return ``{normalized_sql: [file:line, ...]}`` for every ``.execute(...)`` call.

    A first argument that is a string literal is taken as is. A call to
    ``build_event_attendee_query`` with literal arguments is expanded by calling the real function.
    Anything else raises ``ValueError`` so a new, unreadable form of SQL is not silently skipped.
    """
    import main  # imported lazily: conftest must patch the DB connect first

    found = {}
    for name in SOURCES:
        tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "execute" and node.args):
                continue
            arg = node.args[0]
            where = f"{name}:{node.lineno}"
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                sql = arg.value
            elif (isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name)
                  and arg.func.id == "build_event_attendee_query"):
                sql = main.build_event_attendee_query(
                    *[_literal(a) for a in arg.args],
                    **{k.arg: _literal(k.value) for k in arg.keywords},
                )
            else:
                raise ValueError(f"{where}: cannot read the SQL passed to execute: {ast.unparse(arg)}")
            found.setdefault(normalize(sql), []).append(where)
    return found


def _e(sql, params=(), setup=(), teardown=()):
    return {"sql": normalize(sql), "params": tuple(params), "setup": tuple(setup),
            "teardown": tuple(teardown), "test": RUNNER}


INVENTORY = [
    _e("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
       "AND TABLE_NAME = 'server_roles' AND COLUMN_NAME = 'active'"),
    _e("ALTER TABLE server_roles ADD COLUMN active BOOLEAN NOT NULL DEFAULT TRUE",
       setup=("ALTER TABLE server_roles DROP COLUMN active",)),
    _e("UPDATE server_roles SET active = FALSE WHERE guild_id = %s AND active = TRUE", (G,)),
    _e("UPDATE server_roles SET active = TRUE WHERE guild_id = %s AND active = FALSE", (G,)),
    _e("""CREATE TABLE IF NOT EXISTS expired_members (
                discord_user_id BIGINT PRIMARY KEY,
                membership_number VARCHAR(255),
                membership_expiration DATE,
                recorded_at DATETIME NOT NULL
            )"""),
    _e("""INSERT INTO expired_members (discord_user_id, membership_number, membership_expiration, recorded_at)
            VALUES (%s, %s, %s, NOW())
            ON DUPLICATE KEY UPDATE
                membership_number = VALUES(membership_number),
                membership_expiration = VALUES(membership_expiration),
                recorded_at = NOW()""", (U, MN, D)),
    _e("SELECT last_run_date FROM daily_tasks WHERE task_name = %s", ("daily_maintenance",)),
    _e("""INSERT INTO daily_tasks (task_name, last_run_date)
            VALUES (%s, %s)
            ON DUPLICATE KEY UPDATE last_run_date = %s""", ("daily_maintenance", D, D)),
    _e("SELECT user_id FROM banned_users"),
    _e("SELECT user_id FROM unbanned_users"),
    _e("""SELECT ua.discord_user_id, ua.access_token, u.membershipExpiration
                    FROM user_authorizations ua
                    JOIN `mes-portal`.User u ON ua.access_token = u.membershipNumber"""),
    _e("DELETE FROM user_authorizations WHERE discord_user_id = %s", (U,)),
    _e("SELECT guild_id, role_id FROM server_roles WHERE active = TRUE"),
    _e("""SELECT ua.discord_user_id
                        FROM user_authorizations ua
                        JOIN `mes-portal`.User u ON ua.access_token = u.membershipNumber
                        WHERE u.membershipExpiration >= CURDATE()"""),
    _e("SELECT 1 FROM user_authorizations WHERE discord_user_id = %s", (U,)),
    _e("SELECT notified_at FROM unauthorized_users WHERE user_id = %s AND guild_id = %s", (U, G)),
    _e("""INSERT INTO unauthorized_users (user_id, guild_id, notified_at)
                                VALUES (%s, %s, NOW())""", (U, G)),
    _e("SELECT membership_number FROM expired_members WHERE discord_user_id = %s", (U,)),
    _e("DELETE FROM unauthorized_users WHERE user_id = %s AND guild_id = %s", (U, G)),
    _e("SELECT user_id, guild_id FROM user_states"),
    _e("SELECT discord_user_id FROM user_authorizations"),
    _e("SELECT guild_id, role_id FROM server_roles"),
    _e("""SELECT ua.discord_user_id, us.guild_id, sr.role_id
                    FROM user_authorizations ua
                    JOIN user_states us ON ua.discord_user_id = us.user_id
                    JOIN server_roles sr ON us.guild_id = sr.guild_id"""),
    _e("SELECT access_token FROM user_authorizations WHERE discord_user_id = %s", (U,)),
    _e("""SELECT firstName, lastName, membershipNumber, nickname
                                        FROM `mes-portal`.User
                                        WHERE membershipNumber = %s""", (MN,)),
    _e("DELETE FROM user_states WHERE user_id = %s", (U,)),
    _e("SELECT * FROM user_states WHERE timestamp < %s", (DT,)),
    _e("DELETE FROM user_states WHERE timestamp < %s", (DT,)),
    _e("SELECT message_id FROM auth_messages WHERE state = %s", (ST,)),
    _e("DELETE FROM auth_messages where state = %s", (ST,)),
    _e("SELECT guild_id, event_id, role_id FROM server_event_roles"),
    _e("""SELECT DISTINCT ua.discord_user_id
    FROM user_authorizations ua
    JOIN `mes-portal`.User u ON ua.access_token = u.membershipNumber
    JOIN `mes-portal`.EventAttendee ea
      ON (ea.user_id = u.id OR ea.membershipNumberSubmitted = ua.access_token)
    WHERE ea.event_id = %s
      AND u.membershipExpiration >= CURDATE()
""", (EV,)),
    _e("""SELECT 1
    FROM user_authorizations ua
    JOIN `mes-portal`.User u ON ua.access_token = u.membershipNumber
    JOIN `mes-portal`.EventAttendee ea
      ON (ea.user_id = u.id OR ea.membershipNumberSubmitted = ua.access_token)
    WHERE ea.event_id = %s
      AND u.membershipExpiration >= CURDATE()
AND ua.discord_user_id = %s
LIMIT 1""", (EV, U)),
    _e("SELECT discord_user_id FROM user_authorizations WHERE discord_user_id = %s", (U,)),
    _e("""SELECT firstName, lastName FROM `mes-portal`.User
                            WHERE membershipNumber = (SELECT access_token FROM user_authorizations WHERE discord_user_id = %s)""", (U,)),
    _e("SELECT role_id from server_roles WHERE guild_id = %s", (G,)),
    _e("INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE) "
       "ON DUPLICATE KEY UPDATE role_id = %s, active = TRUE", (G, R, R)),
    _e("""INSERT INTO server_logging (guild_id, channel_id)
                        VALUES (%s, %s)
                        ON DUPLICATE KEY UPDATE channel_id = VALUES(channel_id)""", (G, CH)),
    _e("""INSERT INTO server_verification (guild_id, channel_id)
                        VALUES (%s, %s)
                        ON DUPLICATE KEY UPDATE channel_id = VALUES(channel_id)""", (G, CH)),
    _e("SELECT event_id, role_id FROM server_event_roles WHERE guild_id = %s", (G,)),
    _e("INSERT INTO server_event_roles (guild_id, event_id, role_id) VALUES (%s, %s, %s) "
       "ON DUPLICATE KEY UPDATE event_id = %s, role_id = %s", (G, EV, R, EV, R)),
    _e("DELETE FROM server_event_roles WHERE guild_id = %s", (G,)),
    _e("SELECT last_authorized FROM user_authorizations WHERE discord_user_id = %s", (U,)),
    _e("SELECT role_id FROM server_roles WHERE guild_id = %s", (G,)),
    _e("INSERT INTO user_states (state, user_id, guild_id, timestamp) VALUES (%s, %s, %s, %s)", (ST, U, G, DT)),
    _e("""INSERT INTO auth_messages (state, message_id, timestamp)
                    VALUES (%s, %s, %s)""", (ST, 9001, DT)),
    _e("SELECT guild_id FROM server_roles WHERE active = FALSE"),
    _e("SELECT channel_id FROM server_logging WHERE guild_id = %s", (G,)),
    _e("SELECT channel_id FROM server_verification WHERE guild_id = %s", (G,)),
    _e("SELECT name FROM `mes-portal`.PortalEvent WHERE id = %s", (EV,)),
    # server.py
    _e("SELECT user_id FROM user_states WHERE state = %s AND timestamp > %s", (ST, DT)),
    _e("INSERT INTO user_authorizations (discord_user_id, last_authorized, access_token) "
       "VALUES (%s, CURRENT_TIMESTAMP, %s) ON DUPLICATE KEY UPDATE last_authorized = CURRENT_TIMESTAMP", (U, MN)),
]
