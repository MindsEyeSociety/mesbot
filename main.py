#!/usr/bin/python3

import time
import asyncio
import inspect
import linecache
import logging
import sys
import threading
from discord.ext import tasks
import uuid
import datetime
import requests
import mysql.connector
from mysql.connector import errorcode
import os
from dotenv import load_dotenv
import discord
from urllib.parse import urlencode, urlparse, parse_qs
from flask import Flask, request, redirect

from name_utils import format_member_name

load_dotenv()

logging.basicConfig(
    level=getattr(logging, os.getenv('LOG_LEVEL', 'INFO').upper(), logging.INFO),
    format='%(asctime)s %(levelname)s %(name)s: %(message)s'
)
logger = logging.getLogger(__name__)

# Max wall-clock for a single background-loop iteration. If a Discord await hangs (e.g. during
# a gateway reconnect), wait_for cancels the iteration so the loop self-recovers on its next
# tick instead of freezing forever. CHECK is below the 60s interval so a hung pass is cancelled
# before the next tick; DAILY is generous because that pass legitimately fetches members across
# every guild.
CHECK_USER_STATES_TIMEOUT = 50
DAILY_TASK_TIMEOUT = 600

# Watchdog backstop. The per-iteration wait_for above only cancels *cancellable* async hangs; a
# non-cancellable block or a fully-stopped loop slips past it and silently halts role assignment
# for hours (observed repeatedly). Each loop stamps a monotonic heartbeat after every pass; if a
# heartbeat goes stale past these limits, the watchdog os._exit's and supervisor restarts the bot.
# Limits sit well above a normal pass (scan ticks every 60s; daily ticks hourly, heartbeating even
# when gated).
CHECK_USER_STATES_STALL_LIMIT = 240
DAILY_TASK_STALL_LIMIT = 5400

# Order matters: the stall dump lists stalled loops (header and task entries) in this order.
WATCHED_LOOPS = (
    ("check_user_states", "_cus_last_ok", CHECK_USER_STATES_STALL_LIMIT),
    ("daily_task", "_daily_last_ok", DAILY_TASK_STALL_LIMIT),
)

# Bounds the manual await-chain walk so a pathological chain can't make the dump run forever.
STALL_DUMP_MAX_DEPTH = 200

# How long the event scan remembers that an attendee is not in a guild before re-checking via
# REST. Long enough that not-in-guild attendees aren't re-fetched every 60s pass (the original
# 429 storm), short enough that a late joiner still gets their role within minutes.
EVENT_ABSENT_TTL = 600

# Shared matching rule for "this verified member is registered for this event", used by BOTH the
# periodic scan and the on-join grant so the two cannot drift apart. A registration matches when
# the portal-resolved account (EventAttendee.user_id, which the portal also derives from the
# payer's email when the typed number is garbage) is the member, OR the number typed into the
# Zeffy form equals the member's membership number (fallback for rows with no resolved user_id).
# user_authorizations.access_token stores the MES membershipNumber. Takes one %s: the event id.
EVENT_ATTENDEE_MATCH_SQL = """
    FROM user_authorizations ua
    JOIN `mes-portal`.User u ON ua.access_token = u.membershipNumber
    JOIN `mes-portal`.EventAttendee ea
      ON (ea.user_id = u.id OR ea.membershipNumberSubmitted = ua.access_token)
    WHERE ea.event_id = %s
      AND u.membershipExpiration >= CURDATE()
"""


DOCUMENTATION_URL = "https://www.modernenigmasociety.org/mesbot-documentation/"

# The !help replies. Kept as constants so the offline docs test can check them against the
# commands on_message handles (F-005 FR-24); every handled command must appear in one of them.
HELP_TEXT_MEMBER = (
    "!help to show this list of commands.\n"
    "!id <user id> to identify name and membership for a verified member\n"
    "!auth to reauthenticate to the portal, this will extend or create your login token. \n"
    "!expire will delete your login token \n"
    f" Please visit {DOCUMENTATION_URL} for more information."
)
HELP_TEXT_ADMIN = (
    "!help to show this list of commands.\n"
    "!role to configure what role MESBot will assign to verified members.(Available only to admins)\n"
    "!id <user id> to identify name and membership number for a verified member.\n"
    "!auth to reauthenticate to the portal, this will extend or create your login token. \n"
    "!expire will delete your login token \n"
    " !setlog [#channel] to set the logging channel for the bot (or run it in that channel).(Available only to admins) \n"
    " !setver #channel to set the verification channel where welcome messages are posted.(Available only to admins) \n"
    f" Please visit {DOCUMENTATION_URL} for more information.\n"
    "!setevent <event_id> <role> to configure event role assignment (admin). "
    "!clearevent to remove the event configuration (admin)."
)

# Discord snowflakes are unsigned 64-bit; anything outside is not an id and would only reach
# Discord or MySQL to fail there.
DISCORD_ID_MAX = 2**64 - 1


def parse_discord_id(text):
    """Parse command text as a Discord id, accepting only ASCII digits in the 64-bit range.

    ``str.isdigit``/``int`` alone accept non-ASCII digits (``"²"`` passes ``isdigit`` but
    ``int`` rejects it; ``"٣"`` parses as 3), so this checks the characters itself.

    @param text: The raw argument, e.g. ``"629679322210369537"``; surrounding whitespace is
        ignored.
    @return The id as an int, or None if ``text`` is not 1..2**64-1 in plain ASCII digits.

    Example: ``parse_discord_id(" 42 ")`` -> 42; ``parse_discord_id("<@42>")`` -> None.
    """
    if not isinstance(text, str):
        return None
    text = text.strip()
    if not text or not text.isascii() or not text.isdigit():
        return None
    value = int(text)
    return value if 0 < value <= DISCORD_ID_MAX else None


def build_event_attendee_query(select, extra_where="", suffix=""):
    """Compose a query over the shared event-attendee match (EVENT_ATTENDEE_MATCH_SQL).

    Exists so every grant path selects from the identical join/filter. The event id is always
    the first ``%s``; any placeholders in ``extra_where`` follow it.

    @param select: Select clause, e.g. ``"SELECT DISTINCT ua.discord_user_id"``.
    @param extra_where: Optional extra conditions, each starting with ``AND`` (may hold ``%s``).
    @param suffix: Optional trailing clause such as ``"LIMIT 1"``.
    @return The full SQL string.

    Example:
        build_event_attendee_query("SELECT 1", "AND ua.discord_user_id = %s", "LIMIT 1")
        # execute with (event_id, discord_user_id)
    """
    return f"{select}{EVENT_ATTENDEE_MATCH_SQL}{extra_where}\n{suffix}"


def db_connect():
    """Open a MySQL connection for the bot, with autocommit ON.

    ``autocommit=True`` is load-bearing, not a style choice. mysql-connector defaults it to
    False, and the server runs REPEATABLE READ, so a connection's first SELECT pins a consistent
    snapshot that survives until the transaction ends. The background loops read far more often
    than they write, so an idle pass never commits — the snapshot then never refreshes and rows
    committed by the *other* process (server.py's oauth_callback writing user_authorizations)
    stay invisible to this one indefinitely. That silently strands verified members: the loop
    ticks, sees nothing to do, and never assigns the role. Autocommit ends each statement's
    transaction, so every query reads fresh data. The explicit ``cnx.commit()`` calls after
    writes remain correct (they become no-ops).

    @return An open ``mysql.connector`` connection to the bot database.
    @throws mysql.connector.Error if the database cannot be reached.
    @see server.py's ``db_connect`` — the same fix on the Flask side of the same database.
    """
    return mysql.connector.connect(
        user=os.getenv('DB_USER'),
        password=os.getenv('DB_PASSWORD'),
        host=os.getenv('DB_SERVER'),
        database=os.getenv('DB_DATABASE'),
        autocommit=True,
    )


def get_cursor():
    """Return a DB cursor, reconnecting the global connection if it went stale.

    Tries ping/reconnect first; falls back to a fresh connection. Raises
    mysql.connector.Error if the DB cannot be reached after all attempts.
    """
    global cnx
    try:
        cnx.ping(reconnect=True, attempts=3, delay=2)
    except mysql.connector.Error:
        cnx = db_connect()
    return cnx.cursor()


def _migrate_server_roles_active():
    """Add the `active` column to `server_roles` if it is missing, so departed guilds can be kept.

    MySQL 8.4 has no `ADD COLUMN IF NOT EXISTS`, so this checks `information_schema.COLUMNS`
    first and only then runs the ALTER. Safe to run on every startup; existing rows default to
    active. Logs INFO when the migration actually ran.

    @returns True if the ALTER ran, False if the column already existed.
    @throws mysql.connector.Error if the database cannot be reached or a statement fails.

    Example::

        _migrate_server_roles_active()
        # INFO: Migrated server_roles: added active column
        # -> True (first startup); False thereafter

    @see MyClient._ensure_schema
    """
    cursor = get_cursor()
    try:
        cursor.execute(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'server_roles' "
            "AND COLUMN_NAME = 'active'"
        )
        if cursor.fetchone() is not None:
            return False
        cursor.execute("ALTER TABLE server_roles ADD COLUMN active BOOLEAN NOT NULL DEFAULT TRUE")
    finally:
        cursor.close()
    logger.info("Migrated server_roles: added active column")
    return True


def deactivate_guild(guild_id):
    """Mark a guild the bot has left as inactive, keeping all of its configuration.

    Sets `server_roles.active` to FALSE so the daily run stops trying to fetch the guild. Only an
    active row changes, so repeat calls are no-ops. No guild config is deleted. Logs one WARNING,
    only on the active -> inactive transition (rowcount > 0). Errors propagate so the callers'
    fatal-DB handling still sees them.

    @param guild_id: Discord id of the guild to mark inactive.
    @returns True if the guild was newly marked inactive, False otherwise (already inactive, or
        no server_roles row).
    @throws mysql.connector.Error if the database cannot be reached or the update fails.

    Example::

        deactivate_guild(689568652760186967)
        # WARNING: Guild 689568652760186967 marked inactive; its config is kept
        # -> True
        deactivate_guild(689568652760186967)
        # -> False

    @see reactivate_guild
    @see MyClient.on_guild_remove
    @see MyClient._deactivate_if_departed
    """
    cursor = get_cursor()
    try:
        cursor.execute(
            "UPDATE server_roles SET active = FALSE WHERE guild_id = %s AND active = TRUE",
            (guild_id,),
        )
        changed = cursor.rowcount > 0
    finally:
        cursor.close()
    if changed:
        logger.warning(f"Guild {guild_id} marked inactive; its config is kept")
    return changed


def reactivate_guild(guild_id):
    """Mark a previously inactive guild active again, e.g. because the bot rejoined it.

    Sets `server_roles.active` back to TRUE; only an inactive row changes. No guild config is
    touched. Logs INFO on the inactive -> active transition. Errors propagate.

    @param guild_id: Discord id of the guild to reactivate.
    @returns True if the guild was reactivated, False if it was not inactive.
    @throws mysql.connector.Error if the database cannot be reached or the update fails.

    Example::

        reactivate_guild(689568652760186967)
        # INFO: Guild 689568652760186967 reactivated
        # -> True

    @see deactivate_guild
    @see MyClient.on_guild_join
    """
    cursor = get_cursor()
    try:
        cursor.execute(
            "UPDATE server_roles SET active = TRUE WHERE guild_id = %s AND active = FALSE",
            (guild_id,),
        )
        changed = cursor.rowcount > 0
    finally:
        cursor.close()
    if changed:
        logger.info(f"Guild {guild_id} reactivated")
    return changed


def format_dm_failure_message(display_name, member_id, what, error, retry_hint=""):
    """Build the admin-facing logging-channel text for a DM the bot could not deliver.

    Names the member (display name, mention and id) so admins can find them, says what
    was not delivered, gives a short reason, and tells admins how to fix it.

    @param display_name: Member's server display name.
    @param member_id: Member's Discord user id (used for the mention and the id).
    @param what: Short noun phrase for what failed to send, e.g. "the verification link".
    @param error: The exception raised by ``send``. A ``discord.Forbidden`` with code
        50007 or 50278 is reported as blocked DMs; anything else uses the exception text.
    @param retry_hint: Optional clause appended to the advice, e.g. "then run !auth again".
    @return: The message string.

    Example::

        format_dm_failure_message("Sam", 42, "the verification link", err, "then run !auth again")
        # "⚠️ Could not DM the verification link to Sam (<@42>, id 42): the member's privacy
        #  settings block DMs from this bot. Ask them to enable 'Direct Messages' from server
        #  members in this server's Privacy Settings, then run !auth again."
    """
    if isinstance(error, discord.Forbidden) and getattr(error, "code", None) in (50007, 50278):
        reason = "the member's privacy settings block DMs from this bot"
    else:
        reason = str(error) or type(error).__name__
    advice = "Ask them to enable 'Direct Messages' from server members in this server's Privacy Settings"
    if retry_hint:
        advice += f", {retry_hint}"
    return f"⚠️ Could not DM {what} to {display_name} (<@{member_id}>, id {member_id}): {reason}. {advice}."


# --- Stall dump -----------------------------------------------------------------------------
# Everything below is synchronous on purpose: the dump runs inside the watchdog pass while some
# resource is hung, so it must never await (it could hang on the very thing that stalled).
# It records code locations only (file, line, function, source line) and names awaitables by
# type, never locals, arguments or reprs, so no token or member data can reach the log.

def _stall_log(message):
    """Log one stall-dump entry; swallow logging failures so the restart is never blocked."""
    try:
        logger.critical(message)
    except Exception:
        pass


def _describe_error(error):
    # Exception text is capped so a chatty error can't flood the log during a restart.
    try:
        text = str(error)
    except Exception:
        text = ""
    text = text[:200]
    return f"{type(error).__name__}: {text}" if text else type(error).__name__


def _format_frame(frame):
    """Return the code location of one frame as traceback-style lines (no locals)."""
    code = frame.f_code
    lineno = frame.f_lineno
    text = f'  File "{code.co_filename}", line {lineno}, in {code.co_name}'
    source = linecache.getline(code.co_filename, lineno).strip()
    if source:
        text += f"\n    {source}"
    return text


def _frame_and_next(awaitable):
    """Return ``(frame, next awaitable)`` for a coroutine, generator or async generator.

    Returns ``(None, None)`` for anything without a frame (futures, C-level awaitables).
    """
    for frame_attr, next_attr in (("cr_frame", "cr_await"),
                                  ("gi_frame", "gi_yieldfrom"),
                                  ("ag_frame", "ag_await")):
        if hasattr(awaitable, frame_attr):
            return getattr(awaitable, frame_attr), getattr(awaitable, next_attr, None)
    return None, None


def _task_await_chain(task):
    """Return the lines of ``task``'s await chain, outermost coroutine first.

    ``Task.print_stack`` shows only the outermost frame of a suspended task; this walks
    ``cr_await``/``gi_yieldfrom``/``ag_await`` down to the innermost suspension point, and ends
    with the type of a frameless awaitable (e.g. ``Future``) the innermost frame is waiting on.
    """
    if task.done():
        state = "cancelled" if task.cancelled() else "finished"
        return [f"  (task is done: {state}; no await chain)"]
    coro = task.get_coro()
    if coro is None:
        return ["  (task has no coroutine; no await chain)"]
    lines = []
    if inspect.iscoroutine(coro) and inspect.getcoroutinestate(coro) == inspect.CORO_CREATED:
        lines.append("  (task not yet started)")
    # The future the task is blocked on. Needed because the C ``await fut`` hands the coroutine an
    # opaque ``FutureIter`` that doesn't expose the future, so the walk alone can't name its type.
    waiter = getattr(task, "_fut_waiter", None)
    seen = set()
    current = coro
    for _ in range(STALL_DUMP_MAX_DEPTH):
        if current is None:
            if waiter is not None:
                lines.append(f"  awaiting <{type(waiter).__qualname__}>")
            return lines
        if id(current) in seen:
            lines.append("  ... (await cycle detected; chain truncated)")
            return lines
        seen.add(id(current))
        frame, nxt = _frame_and_next(current)
        if frame is None:
            if hasattr(current, "cr_frame") or hasattr(current, "gi_frame") or hasattr(current, "ag_frame"):
                lines.append(f"  <{type(current).__qualname__}> (finished; no frame)")
            else:
                awaited = current
                if not isinstance(current, asyncio.Future) and waiter is not None:
                    awaited = waiter
                lines.append(f"  awaiting <{type(awaited).__qualname__}>")
            return lines
        lines.append(_format_frame(frame))
        current = nxt
    if current is not None:
        lines.append(f"  ... (chain truncated after {STALL_DUMP_MAX_DEPTH} entries)")
    return lines


def _task_name(task):
    try:
        return task.get_name()
    except Exception:
        return f"<unnamed {type(task).__name__}>"


def _dump_task(task, stalled_loop=None):
    """Log one task's entry: ``STALL-DUMP task <name>`` (+ stalled-loop marker), then its chain."""
    name = _task_name(task)
    try:
        header = f"STALL-DUMP task {name}"
        if stalled_loop:
            header += f" [STALLED LOOP: {stalled_loop}]"
        _stall_log("\n".join([header] + _task_await_chain(task)))
    except Exception as e:
        _stall_log(f"STALL-DUMP error dumping task {name}: {_describe_error(e)}")


def _dump_threads():
    """Log every live thread's current Python stack, one entry per thread, outermost frame first."""
    try:
        frames = sys._current_frames()
        names = {t.ident: t.name for t in threading.enumerate()}
    except Exception as e:
        _stall_log(f"STALL-DUMP error listing threads: {_describe_error(e)}")
        return
    for ident, top in frames.items():
        name = names.get(ident, "<unknown>")
        try:
            stack = []
            frame = top
            while frame is not None and len(stack) < STALL_DUMP_MAX_DEPTH:
                stack.append(_format_frame(frame))
                frame = frame.f_back
            if frame is not None:
                stack.append(f"  ... (stack truncated after {STALL_DUMP_MAX_DEPTH} frames)")
            stack.reverse()
            _stall_log("\n".join([f"STALL-DUMP thread {name} (ident {ident})"] + stack))
        except Exception as e:
            _stall_log(f"STALL-DUMP error dumping thread {name} (ident {ident}): {_describe_error(e)}")
    del frames


def _stalled_loop_report(client, now):
    """Return ``[(loop name, age seconds, limit seconds, asyncio task or None)]`` for stalled loops.

    Same rule as ``MyClient._loops_stalled`` (a ``None`` heartbeat is never stalled), but says
    which loop it is and which task runs it, for the dump.
    """
    report = []
    for loop_name, attr, limit in WATCHED_LOOPS:
        last = getattr(client, attr, None)
        if last is None or now - last <= limit:
            continue
        task = None
        try:
            task = getattr(client, loop_name).get_task()
        except Exception:
            pass
        report.append((loop_name, now - last, limit, task))
    return report


def dump_stall_diagnostics(stalled, tasks=None):
    """Log the stall dump: header, stalled loops' tasks, every other task, then every thread.

    Plain (non-async) so it can't hang on the stalled resource and can run without an event loop.

    @param stalled: output of ``_stalled_loop_report``.
    @param tasks: snapshot of asyncio tasks to dump; defaults to ``asyncio.all_tasks()``. With no
        running loop (e.g. called from plain synchronous code), the tasks of the stalled loops'
        event loops are used instead.

    Example: ``dump_stall_diagnostics(_stalled_loop_report(client, time.monotonic()))``
    """
    # Each step is guarded on its own so one failure (FR-9) never suppresses the later steps.
    try:
        parts = []
        for loop_name, age, limit, task in stalled:
            part = f"{loop_name} heartbeat {int(age)}s old (limit {limit}s)"
            if task is None or task.done():
                part += ", no running task"
            parts.append(part)
        _stall_log("STALL-DUMP header: background loop stalled past its limit; dumping diagnostics "
                   "before restart: " + "; ".join(parts))
    except Exception as e:
        _stall_log(f"STALL-DUMP error building header: {_describe_error(e)}")

    if tasks is None:
        tasks = _snapshot_tasks(stalled)
    try:
        tasks = list(tasks)
    except Exception as e:
        _stall_log(f"STALL-DUMP error listing asyncio tasks: {_describe_error(e)}")
        tasks = []

    dumped = set()
    try:
        for loop_name, _age, _limit, task in stalled:
            if task is None or id(task) in dumped:
                continue
            dumped.add(id(task))
            _guarded_dump_task(task, stalled_loop=loop_name)
    except Exception as e:
        _stall_log(f"STALL-DUMP error dumping stalled loop tasks: {_describe_error(e)}")

    others = [t for t in tasks if id(t) not in dumped]
    try:
        others.sort(key=_task_name)
    except Exception:
        pass
    for task in others:
        _guarded_dump_task(task)

    try:
        _dump_threads()
    except Exception as e:
        _stall_log(f"STALL-DUMP error dumping threads: {_describe_error(e)}")


def _guarded_dump_task(task, stalled_loop=None):
    # ``_dump_task`` already catches its own errors; this also covers a failure in that handler,
    # so the dump still moves on to the next task.
    try:
        _dump_task(task, stalled_loop=stalled_loop)
    except Exception as e:
        _stall_log(f"STALL-DUMP error dumping task {_task_name(task)}: {_describe_error(e)}")


def _snapshot_tasks(stalled):
    """Return the asyncio task snapshot for the dump, taken once at its start.

    ``asyncio.all_tasks()`` needs a running loop; when there isn't one, fall back to
    ``all_tasks(loop)`` for the loops the stalled tasks belong to, which works on a non-running loop.
    """
    try:
        return asyncio.all_tasks()
    except RuntimeError:
        pass
    except Exception as e:
        _stall_log(f"STALL-DUMP error listing asyncio tasks: {_describe_error(e)}")
        return ()
    found = set()
    try:
        loops = []
        for _name, _age, _limit, task in stalled:
            if task is None:
                continue
            loop = task.get_loop()
            if all(loop is not seen for seen in loops):
                loops.append(loop)
        for loop in loops:
            found.update(asyncio.all_tasks(loop))
    except Exception as e:
        _stall_log(f"STALL-DUMP error listing asyncio tasks: {_describe_error(e)}")
    return found


class MyClient(discord.Client):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.check_user_states_task = None  # Store the task reference
        self._event_absent = {}  # (guild_id, discord_id) -> monotonic ts: negative cache for the event scan

    async def setup_hook(self):
        """ Ensures tasks are started after the bot is ready """
        self._ensure_schema()
        if not self.check_user_states.is_running():
            self.check_user_states.start()  # Start the background loop safely
            logger.info("✅ check_user_states loop started!")
        if not self.daily_task.is_running():
            self.daily_task.start()
            logger.info("✅ daily_task loop started!")
        if not self.loop_watchdog.is_running():
            self.loop_watchdog.start()
            logger.info("✅ loop_watchdog loop started!")
        await super().setup_hook()

    def _loops_stalled(self, now):
        """Return True if a monitored background loop has stopped heartbeating past its limit.

        Pure (no I/O) so the watchdog's restart decision is unit-testable. Each loop stamps a
        ``time.monotonic()`` heartbeat after every pass; a loop that hangs uncancellably or stops
        leaves its heartbeat stale. A loop that has not completed its first pass yet (heartbeat
        ``None``) is never considered stalled, so the watchdog can't restart-loop the process at
        boot.

        @param now: current ``time.monotonic()`` value.

        Example: ``self._loops_stalled(time.monotonic())`` → ``False`` in steady state, ``True``
        once the scan's heartbeat is older than ``CHECK_USER_STATES_STALL_LIMIT``.
        """
        for attr, limit in (("_cus_last_ok", CHECK_USER_STATES_STALL_LIMIT),
                            ("_daily_last_ok", DAILY_TASK_STALL_LIMIT)):
            last = getattr(self, attr, None)
            if last is not None and now - last > limit:
                return True
        return False

    @tasks.loop(seconds=60)
    async def loop_watchdog(self):
        """Restart the process if a background loop has stalled past its limit.

        The per-iteration ``wait_for`` handles cancellable async hangs; this catches the rest — a
        non-cancellable block or a fully-stopped loop, which leave the heartbeat stale. The body is
        deliberately trivial (no Discord/DB awaits) so the watchdog itself can't hang; the event
        loop stays alive during these stalls (the gateway keeps resuming), so it fires reliably.
        Before exiting it logs the stall dump (see ``dump_stall_diagnostics``).
        """
        now = time.monotonic()
        if self._loops_stalled(now):
            # Diagnostic: name the stalled loop(s) and dump every task's full await chain and
            # every thread's stack, so the log shows exactly where the stalled work is frozen.
            # Nested so that even a failure while reporting a failure can't block the restart.
            try:
                try:
                    dump_stall_diagnostics(_stalled_loop_report(self, now))
                except Exception as e:
                    _stall_log(f"STALL-DUMP error: {_describe_error(e)}")
            except Exception:
                pass
            os._exit(1)

    def _ensure_schema(self):
        """Create bot-owned tables that aren't part of the base schema, if missing.

        Idempotent (CREATE TABLE IF NOT EXISTS), so it's safe to run on every startup;
        this is how new bot tables ship since the project has no migration system. Currently
        ensures `expired_members`, the audit log of memberships that have lapsed, and migrates
        `server_roles` to carry the `active` column (see :func:`_migrate_server_roles_active`).

        @see _record_expired_member
        @see _migrate_server_roles_active
        """
        cursor = get_cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS expired_members (
                discord_user_id BIGINT PRIMARY KEY,
                membership_number VARCHAR(255),
                membership_expiration DATE,
                recorded_at DATETIME NOT NULL
            )
        """)
        cnx.commit()
        cursor.close()
        _migrate_server_roles_active()

    def _record_expired_member(self, discord_user_id, membership_number, expiration_date):
        """Record (audit) that a member's MES membership has lapsed.

        Upserts one row per Discord user into `expired_members`, refreshed each time the
        membership is found expired. Audit log only: it does not remove Discord roles (the
        daily reconciliation does that). Voluntary `!expire` token removals are deliberately
        NOT recorded here, since those are not membership expirations.

        @param discord_user_id: the Discord user whose membership lapsed.
        @param membership_number: their MES membership number (the stored access_token).
        @param expiration_date: the membershipExpiration date that has now passed.

        Example: self._record_expired_member(629679322210369537, "US2002023241", date(2025,2,1))
        """
        cursor = get_cursor()
        cursor.execute("""
            INSERT INTO expired_members (discord_user_id, membership_number, membership_expiration, recorded_at)
            VALUES (%s, %s, %s, NOW())
            ON DUPLICATE KEY UPDATE
                membership_number = VALUES(membership_number),
                membership_expiration = VALUES(membership_expiration),
                recorded_at = NOW()
        """, (discord_user_id, membership_number, expiration_date))
        cnx.commit()
        cursor.close()

    @staticmethod
    def _classify_unauthorized(existing_entry, now, grace_days=1):
        """Decide what to do with a member who holds the role but isn't authorized.

        Pure decision function (no I/O) so the per-guild cleanup policy is unit-testable in
        isolation from Discord and the database.

        @param existing_entry: the `unauthorized_users` row for THIS (user, guild) as a
            (notified_at,) tuple, or None if not yet flagged in this guild.
        @param now: current datetime, compared against notified_at.
        @param grace_days: days to wait after first flagging before removing the role.
        @returns "insert" to flag + notify, "wait" during the grace window, or "remove".

        Example: MyClient._classify_unauthorized(None, datetime.datetime.now()) -> "insert".
        """
        if not existing_entry:
            return "insert"
        notified_at = existing_entry[0]
        if (now - notified_at).days >= grace_days:
            return "remove"
        return "wait"

    def _gate_should_run(self, task_name):
        """Return True if the once-per-day task `task_name` has not completed today yet.

        @param task_name: the `daily_tasks.task_name` key gating a section of daily work.
        """
        cursor = get_cursor()
        cursor.execute("SELECT last_run_date FROM daily_tasks WHERE task_name = %s", (task_name,))
        result = cursor.fetchone()
        cursor.fetchall()
        cursor.close()
        last_run_date = result[0] if result else datetime.date.min
        return last_run_date < datetime.date.today()

    def _gate_mark_done(self, task_name):
        """Mark `task_name` as completed today.

        Call at the END of a section's work, so an interrupted run leaves the gate open and
        retries on the next tick instead of being marked done before the work finished.

        @param task_name: the `daily_tasks.task_name` key to stamp with today's date.
        """
        cursor = get_cursor()
        cursor.execute("""
            INSERT INTO daily_tasks (task_name, last_run_date)
            VALUES (%s, %s)
            ON DUPLICATE KEY UPDATE last_run_date = %s
        """, (task_name, datetime.date.today(), datetime.date.today()))
        cnx.commit()
        cursor.close()

    @staticmethod
    async def _remove_role_with_retry(member, role, attempts=3, delay=2.0):
        """Remove ``role`` from ``member``, retrying transient Discord API errors.

        Distinguishes the two failure modes the caller must report differently:
        a permission failure (``discord.Forbidden`` — the bot can't manage the role, which
        an admin has to fix) is returned immediately with no retry, while a transient API
        failure (timeout / 5xx) is retried up to ``attempts`` times before giving up.
        discord.py already retries 429 rate limits internally, so the ``HTTPException``s
        that reach here are the ones worth re-attempting.

        @param member: the guild member to remove the role from.
        @param role: the role to remove.
        @param attempts: total tries for transient errors (>= 1).
        @param delay: seconds to wait between transient retries.
        @returns "removed" on success, "forbidden" if the bot lacks permission (no retry),
            or "api_error" if transient errors persisted through every attempt.

        Example: await MyClient._remove_role_with_retry(member, role) -> "removed".
        """
        for attempt in range(1, attempts + 1):
            try:
                await member.remove_roles(role)
                return "removed"
            except discord.Forbidden:
                return "forbidden"
            except discord.HTTPException as e:
                logger.warning(
                    f"Transient Discord API error removing {role.name} from {member.id} "
                    f"(attempt {attempt}/{attempts}): {e}"
                )
                if attempt < attempts:
                    await asyncio.sleep(delay)
        return "api_error"

    async def _remove_expired_member_roles(self, user_id, active_roles):
        """Take the configured member role away from a member whose membership just expired.

        Runs in the daily expiry pass (FR-10), so an expired member loses the role in the same
        pass that records them, instead of waiting out the unverified-member grace period.
        Guilds the bot can't see, members who left, and members without the role are skipped;
        a removal that fails is reported to the guild log, and Section B's unverified-member
        cleanup stays the safety net for it on later runs.

        @param user_id: Discord id of the expired member.
        @param active_roles: ``(guild_id, role_id)`` rows of active ``server_roles``.
        @returns Set of ``(user_id, guild_id)`` pairs where the role was removed.
        """
        removed = set()
        for guild_id, role_id in active_roles:
            guild = self.get_guild(guild_id)
            if guild is None:
                continue
            role = discord.utils.get(guild.roles, id=role_id)
            if role is None:
                continue
            member = guild.get_member(user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(user_id)
                except discord.NotFound:
                    continue
                except discord.HTTPException as e:  # includes Forbidden
                    logger.error(f"Could not fetch expired member {user_id} in {guild.name}: {e}")
                    continue
            if role not in member.roles:
                continue
            result = await self._remove_role_with_retry(member, role)
            if result == "removed":
                removed.add((user_id, guild_id))
                logger.info(f"Removed role {role.name} from expired member {user_id} in guild {guild.name}")
                await self.log_message(guild_id, f"Removed role {role.name} from {member.name}, as their membership has expired.")
            elif result == "forbidden":
                logger.error(f"Unable to remove {role.name} from expired member {user_id} on {guild.name}: bot lacks permission")
                await self.log_message(guild_id, f"⚠️ Unable to remove {role.name} from {member.name} (membership expired): the bot lacks the Manage Roles permission or its role is below {role.name}. An admin must fix the bot's permissions.")
            else:
                logger.error(f"Failed to remove {role.name} from expired member {user_id} on {guild.name}: Discord API timed out after retries")
                await self.log_message(guild_id, f"❌ Could not remove {role.name} from {member.name} (membership expired): Discord API timed out after several attempts. Will retry on a later run.")
        return removed

    @tasks.loop(hours=1) # run every hour
    async def daily_task(self):
        self._daily_last_ok = time.monotonic()  # heartbeat at pass start (see check_user_states)
        await self.wait_until_ready()  # Waits until the bot is connected
        try:
            await asyncio.wait_for(self._daily_task_once(), timeout=DAILY_TASK_TIMEOUT)
        except asyncio.TimeoutError:
            logger.error(f"daily_task stalled >{DAILY_TASK_TIMEOUT}s; iteration cancelled, retrying next tick")

    async def _daily_task_once(self):
        try:
            # check the banlist
            cursor=get_cursor()
            cursor.execute("SELECT user_id FROM banned_users")
            banned_users = [row[0] for row in cursor.fetchall()]
            logger.info(f"Checking bans for {len(banned_users)} users across all servers.")
            for guild in self.guilds:
                #print(f"Checking guild {guild.name}")
                for user_id in banned_users:
                    try:
                        ban_entry = await guild.fetch_ban(discord.Object(id=user_id)) # fetch a banlist if the user is banned
                        #print(f"✅ User {user_id} is already banned in {guild.name}")
                    except discord.errors.Forbidden:
                        #print(f"Missing permission to manage bans in {guild.name}")
                        pass
                    except discord.NotFound:
                        try:
                            await guild.ban(discord.Object(id=user_id), reason="User is on global ban list")
                            await self.log_message(guild.id, f"🚨 Banned user {user_id}")
                            logger.info(f"🚨 Banned user {user_id} in {guild.name}")
                        except discord.Forbidden:
                            await self.log_message(guild.id, f"⚠️ Missing permissions to ban {user_id} from global banlist")
                            logger.warning(f"⚠️ Missing permissions to ban {user_id} in {guild.name}")
                        except discord.HTTPException as e:
                            await self.log_message(guild.id, f"❌ Failed to ban {user_id}: {e}")
                            logger.error(f"❌ Failed to ban {user_id} in {guild.name}: {e}")
                    except discord.HTTPException as e:
                        logger.error(f"Error checking ban for {user_id} in {guild.name}: {e}")
            cursor.close()
            #clearing users from banlist
            cursor=get_cursor()
            cursor.execute("SELECT user_id FROM unbanned_users")
            unbanned_users = [row[0] for row in cursor.fetchall()]
            logger.info(f"Checking unbans for {len(unbanned_users)} users across all servers.")
            for guild in self.guilds:
                for user_id in unbanned_users:
                    try:
                        bans = [ban async for ban in guild.bans()]
                    except discord.Forbidden:
                        #print(f"Missing permissions to fetch bans in guild {guild.name}.")
                        continue
                    except discord.HTTPException as e:
                        logger.error(f"Error fetching bans for guild {guild.name}: {e}")
                        continue
                    banned_user_ids = {ban_entry.user.id for ban_entry in bans}
                    for user_id in unbanned_users:
                        if user_id in banned_user_ids:
                            try:
                                user = discord.Object(id=user_id)
                                await guild.unban(user, reason="User is on unbanned list; removing ban.")
                                logger.info(f"Unbanned user {user_id} in guild {guild.name}.")
                            except discord.Forbidden:
                                logger.warning(f"Missing permissions to unban user {user_id} in guild {guild.name}.")
                            except discord.HTTPException as e:
                                logger.error(f"Error unbanning {user_id} in guild {guild.name}: {e}")
            cursor.close()

            # (user_id, guild_id) pairs whose role Section A already removed for expiry, so
            # Section B doesn't also send them a "please validate" reminder in the same run
            # if the member list it fetches is stale.
            expired_role_removed = set()

            # --- Section A: membership-expiration notices + expired-member audit log ---
            # Gated on its own daily key and marked done only on completion (see
            # _gate_mark_done), so an interrupted run retries next tick rather than being
            # marked done up front, while still not re-sending notices twice the same day.
            if self._gate_should_run('expiration_notifications'):
                logger.info(f"Running expiration notifications for {datetime.date.today()}")
                cursor = get_cursor()
                cursor.execute("""
                    SELECT ua.discord_user_id, ua.access_token, u.membershipExpiration
                    FROM user_authorizations ua
                    JOIN `mes-portal`.User u ON ua.access_token = u.membershipNumber
                """)
                users = cursor.fetchall()
                cursor.close()
                today = datetime.datetime.today().date()
                notify_days = [28,14,7,0] # notify at 4 weeks, 2 weeks, 1 week and day of expiration
                active_roles = None  # loaded on the first expired member only
                for user in users:
                    user_id = user[0]
                    membership_number = user[1]
                    expiration_date = user[2]

                    if expiration_date is None:
                        logger.warning(f"{user} invalid expiration date")
                        continue

                    days_until_expiration = (expiration_date - today).days

                    logger.debug(f"Discord id:{user_id} member id:{user[1]} expiration date:{expiration_date} days left:{days_until_expiration}")
                    if days_until_expiration in notify_days:
                        try:
                            discord_user = await self.fetch_user(user_id)
                            if discord_user:
                                await discord_user.send(f"🔔 Your membership will expire on {expiration_date}.")
                                logger.info(f"Notified user {user_id} about membership expiration on {expiration_date}.")
                        except Exception:
                            logger.error(f"Could not send message to user {user_id}.")

                    if days_until_expiration < 0:
                        # Expired: record it (audit) BEFORE dropping the authorization.
                        self._record_expired_member(user_id, membership_number, expiration_date)
                        cursor = get_cursor()
                        cursor.execute("DELETE FROM user_authorizations WHERE discord_user_id = %s", (user_id,))
                        cnx.commit()
                        cursor.close()
                        logger.info(f"Recorded and removed expired user {user_id} from user_authorizations.")
                        if active_roles is None:
                            cursor = get_cursor()
                            cursor.execute("SELECT guild_id, role_id FROM server_roles WHERE active = TRUE")
                            active_roles = cursor.fetchall()
                            cursor.close()
                        expired_role_removed.update(
                            await self._remove_expired_member_roles(user_id, active_roles))

                self._gate_mark_done('expiration_notifications')
                logger.info("Expiration notifications complete.")
            else:
                logger.info("Skipping expiration notifications, already complete today.")

            # --- Section B: member-role reconciliation + unauthorized-role cleanup ---
            # Idempotent, so marking it done only on completion lets an interrupted run retry.
            if self._gate_should_run('daily_maintenance'):
                logger.info(f"Running daily maintenance for {datetime.date.today()}")
                # A guild that rejoined while the bot was offline is back in the cache.
                self._reactivate_cached_guilds()
                cursor = get_cursor()
                cursor.execute("SELECT guild_id, role_id FROM server_roles WHERE active = TRUE")
                servers = cursor.fetchall()
                cursor.close()

                # Dedupe only the outbound DMs across guilds in this run; the per-guild role
                # work below always runs, so a member is reconciled in EVERY server they're in
                # rather than only the first one encountered.
                dm_notified = set()

                for server in servers:
                    guild_id = server[0]
                    role_id = server[1]

                    try:
                        guild = await self.fetch_guild(guild_id)
                    except discord.NotFound:
                        self._deactivate_if_departed(guild_id)
                        continue
                    except discord.HTTPException as e:  # includes Forbidden
                        logger.error(f"Could not fetch guild {guild_id}, skipping it this run: {e}")
                        continue
                    if not guild:
                        self._deactivate_if_departed(guild_id)
                        continue

                    role = discord.utils.get(guild.roles, id=role_id)
                    if not role:
                        logger.warning(f"Role id {role_id} not found")
                        continue

                    try:
                        members = [member async for member in guild.fetch_members()]
                    except discord.HTTPException as e:  # includes Forbidden
                        logger.error(f"Could not fetch members of {guild.name}, skipping it this run: {e}")
                        continue
                    logger.info(f"Fetched {len(members)} members from {guild.name}")

                    # Self-heal: grant the configured role to any member who is verified with a
                    # currently-valid membership but is missing it. This is the permanent-record
                    # safety net for the per-OAuth assignment path in check_user_states — if that
                    # path is ever interrupted, the daily run reconciles from user_authorizations.
                    # Silent on purpose: no welcome DMs/channel posts during a bulk reconcile.
                    cursor = get_cursor()
                    cursor.execute("""
                        SELECT ua.discord_user_id
                        FROM user_authorizations ua
                        JOIN `mes-portal`.User u ON ua.access_token = u.membershipNumber
                        WHERE u.membershipExpiration >= CURDATE()
                    """)
                    valid_authorized = {row[0] for row in cursor.fetchall()}
                    cursor.close()
                    for member in members:
                        if member.id in valid_authorized and role not in member.roles:
                            try:
                                await member.add_roles(role)
                                logger.info(f"Self-heal: assigned role {role.name} to {member.display_name} in {guild.name}")
                                await self.log_message(guild_id, f"✅ Self-heal: assigned role {role.name} to {member.display_name} (membership verified).")
                            except (discord.Forbidden, discord.HTTPException) as e:
                                logger.error(f"Self-heal: failed to assign {role.name} to {member.id} in {guild.name}: {e}")

                    users_with_role = [member.id for member in members if role in member.roles]
                    members_by_id = {member.id: member for member in members}

                    logger.info(f"Users with {role_id} are {users_with_role}")
                    for user_id in users_with_role:
                        if (user_id, guild_id) in expired_role_removed:
                            continue
                        cursor = get_cursor()
                        cursor.execute("SELECT 1 FROM user_authorizations WHERE discord_user_id = %s", (user_id,))
                        is_authorized = cursor.fetchone()
                        cursor.fetchall()
                        cursor.close()
                        if is_authorized:
                            continue

                        # Unauthorized in THIS guild. Look up the guild-scoped flag (NOT just
                        # by user_id) and decide independently per guild, so a member in
                        # several servers is cleaned up in each one.
                        cursor = get_cursor()
                        cursor.execute(
                            "SELECT notified_at FROM unauthorized_users WHERE user_id = %s AND guild_id = %s",
                            (user_id, guild_id)
                        )
                        existing_entry = cursor.fetchone()
                        cursor.fetchall()
                        cursor.close()

                        action = self._classify_unauthorized(existing_entry, datetime.datetime.now())

                        if action == "insert":
                            cursor = get_cursor()
                            cursor.execute("""
                                INSERT INTO unauthorized_users (user_id, guild_id, notified_at)
                                VALUES (%s, %s, NOW())
                            """, (user_id, guild_id))
                            cnx.commit()
                            cursor.close()
                            logger.info(f"Logged unauthorized user {user_id} in guild {guild.name}.")
                            member = members_by_id.get(user_id)

                            cursor = get_cursor()
                            cursor.execute("SELECT membership_number FROM expired_members WHERE discord_user_id = %s", (user_id,))
                            expired_entry = cursor.fetchone()
                            cursor.fetchall()
                            cursor.close()
                            membership_number = expired_entry[0] if expired_entry else None

                            name = member.display_name if member else f"user {user_id}"
                            suffix = f" (previous MES membership number: {membership_number})" if membership_number else ""
                            await self.log_message(guild.id, f"{name} has role {role.name} but has not verified.{suffix}")
                            if member and user_id not in dm_notified:
                                dm_notified.add(user_id)  # at most one "please validate" DM per run
                                try:
                                    await member.send("Please follow the steps provided to validate your membership.")
                                except Exception as e:
                                    await self.notify_dm_failure(guild.id, member, "the validation reminder", e, "then run !auth")
                                else:
                                    # on_member_join reports its own DM failure, so only reached when DMs work.
                                    try:
                                        await self.on_member_join(member)
                                    except Exception as e:
                                        logger.error(f"Error sending auth link to user {user_id}: {e}")
                        elif action == "remove":
                            try:
                                member = await guild.fetch_member(user_id)
                            except discord.NotFound:
                                member = None  # left the server; handled as "not found" below
                            except discord.HTTPException as e:  # includes Forbidden
                                logger.error(f"Could not fetch member {user_id} in {guild.name}, skipping: {e}")
                                continue
                            if member:
                                result = await self._remove_role_with_retry(member, role)
                                if result == "removed":
                                    logger.info(f"Removed role {role.name} from user {user_id} in guild {guild.name}")
                                    await self.log_message(guild.id, f"Removed role {role.name} from {member.name}, as they have not validated their membership.")
                                    if user_id not in dm_notified:
                                        dm_notified.add(user_id)
                                        try:
                                            await member.send(f"Your role '{role.name}' on '{guild.name}' has been removed as you have not validated your membership.")
                                        except Exception as e:
                                            await self.notify_dm_failure(guild.id, member, "the role-removal notice", e)
                                    # Clear the flag only AFTER a successful removal, so any
                                    # failure keeps the flag and retries without re-notifying.
                                    cursor = get_cursor()
                                    cursor.execute("DELETE FROM unauthorized_users WHERE user_id = %s AND guild_id = %s", (user_id, guild_id))
                                    cnx.commit()
                                    cursor.close()
                                elif result == "forbidden":
                                    # Admin-fixable: the bot can't manage this role. Report every run.
                                    logger.error(f"Unable to remove {role.name} from user {user_id} on {guild.name}: bot lacks permission")
                                    await self.log_message(guild.id, f"⚠️ Unable to remove {role.name} from {member.name}: the bot lacks the Manage Roles permission or its role is below {role.name}. An admin must fix the bot's permissions.")
                                else:  # api_error — transient failures persisted through retries
                                    logger.error(f"Failed to remove {role.name} from user {user_id} on {guild.name}: Discord API timed out after retries")
                                    await self.log_message(guild.id, f"❌ Could not remove {role.name} from {member.name}: Discord API timed out after several attempts. Will retry on the next run.")
                            else:
                                logger.warning(f"Unauthorized user {user_id} not found on server {guild.name}")
                self._gate_mark_done('daily_maintenance')
                logger.info("Daily task complete.")
            else:
                logger.info("Skipping daily task, already complete.")
        except mysql.connector.Error as e:
            logger.critical(f"Fatal DB error in daily_task, exiting: {e}")
            os._exit(1)



    @tasks.loop(seconds=60) # run every 60 seconds
    async def check_user_states(self):
        # Heartbeat at the START of the pass, not the end. If the body hangs in a way wait_for
        # can't cancel (so the wrapper never returns), the heartbeat still advanced when the pass
        # began — it then goes stale and the watchdog fires. Stamping only after a *completed*
        # pass left the very first pass's hang invisible (heartbeat stayed None, so the watchdog's
        # None-guard ignored it), which let a stall persist for hours.
        self._cus_last_ok = time.monotonic()
        try:
            await asyncio.wait_for(self._check_user_states_once(), timeout=CHECK_USER_STATES_TIMEOUT)
        except asyncio.TimeoutError:
            logger.error(f"check_user_states stalled >{CHECK_USER_STATES_TIMEOUT}s; iteration cancelled, retrying next tick")

    async def _check_user_states_once(self):
        try:
            cursor=get_cursor()

            cursor.execute("SELECT user_id, guild_id FROM user_states")
            cursor.fetchall()
            #print("user_states:", cursor.fetchall())

            cursor.execute("SELECT discord_user_id FROM user_authorizations")
            cursor.fetchall()
            #print("user_authorizations:", cursor.fetchall())

            cursor.execute("SELECT guild_id, role_id FROM server_roles")
            cursor.fetchall()
            #print("server_roles:", cursor.fetchall())


            #print(f"Checking for authorizations and cleaning up state table at {datetime.datetime.now()}")
            # check if we have any new authorizations
            cursor.execute("""
                    SELECT ua.discord_user_id, us.guild_id, sr.role_id
                    FROM user_authorizations ua
                    JOIN user_states us ON ua.discord_user_id = us.user_id
                    JOIN server_roles sr ON us.guild_id = sr.guild_id
                """)
            results = cursor.fetchall()
            cursor.close()
            #print(f"Found {len(results)}")
            for user_id, guild_id, role_id in results:
                logger.info(f"User id: {user_id} guild id: {guild_id} role id: {role_id}")
                guild = member = None
                try:
                    guild = await self.fetch_guild(guild_id)
                    member = await guild.fetch_member(user_id) if guild else None
                except (discord.NotFound, discord.Forbidden):
                    # Bot removed from the guild / member left: fall through to the "not found"
                    # reporting below (guild or member left as None), which also clears the
                    # user_states row so it isn't retried forever.
                    pass
                except discord.HTTPException as e:
                    # Transient: keep the user_states row (it expires on its own) and move on.
                    logger.error(f"Could not fetch guild {guild_id} / member {user_id}, will retry: {e}")
                    continue
                if guild:
                    if member:
                        role = discord.utils.get(guild.roles, id=role_id)
                        if role:
                            try:
                                await member.add_roles(role)
                                                        # === Get user info for welcome message ===
                                cursor = get_cursor()
                                cursor.execute("SELECT access_token FROM user_authorizations WHERE discord_user_id = %s", (user_id,))
                                auth_row = cursor.fetchone()
                                cursor.fetchall()

                                if auth_row and auth_row[0]:
                                    cursor.execute("""
                                        SELECT firstName, lastName, membershipNumber, nickname
                                        FROM `mes-portal`.User
                                        WHERE membershipNumber = %s
                                    """, (auth_row[0],))
                                    user_row = cursor.fetchone()
                                    cursor.fetchall()
                                    cursor.close()

                                    # Public messages honor the member's preferred name (handbook);
                                    # internal logs keep the legal name for moderation.
                                    display_name = format_member_name(user_row[0], user_row[1], user_row[3]) if user_row else "Unknown"
                                    legal_name = f"{user_row[0]} {user_row[1]}" if user_row else "Unknown"
                                    auth_result = f"({user_row[2]})" if user_row else ""
                                else:
                                    display_name = ""
                                    legal_name = ""
                                    auth_result = ""

                                welcome_text = f"Welcome {member.mention} {display_name} {auth_result} membership verified!"

                                # Send welcome message
                                ver_channel_id = await self.get_ver_channel(guild_id)
                                if ver_channel_id:
                                    ver_channel = await guild.fetch_channel(ver_channel_id)
                                    if ver_channel:
                                        await ver_channel.send(welcome_text)
                                    else:
                                        await self.log_message(guild_id, f"⚠️ Verification channel {ver_channel_id} no longer exists!")
                                else:
                                    await self.log_message(guild_id, welcome_text)

                                await self.log_message(guild_id, f"Member {member.name} {legal_name} {auth_result} assigned role {role.name} via stored token.")
                                try:
                                    await member.send(f"✅ You've been assigned the role '{role.name}' on {guild.name} automatically.")
                                except (discord.Forbidden, discord.HTTPException) as e:
                                    # The role is already added; a DM failure must not read as a role failure.
                                    await self.notify_dm_failure(guild_id, member, "the role-assigned notice", e)
                                logger.info(f"✅ Assigned role {role.name} to {member.display_name} in {guild.name}")
                                await self.log_message(guild_id, f"✅ Assigned role {role.name} to {member.display_name}.")
                            except Exception:
                                logger.error(f"Error assigning role {role.name} to {member.display_name} in {guild.name}")
                                await self.log_message(guild_id, f"Error assigning role {role.name} to {member.display_name}. Please check bot permissions.")
                        else:
                            logger.warning(f"⚠️ Role with ID {role_id} not found in guild {guild.name}.")
                            await self.log_message(guild_id, f"⚠️ Role with ID {role_id} not found.")
                    else:
                        logger.warning(f"⚠️ Member {user_id} not found in guild {guild_id}.")
                        await self.log_message(guild_id, f"⚠️ Member {user_id} not found on this server.")
                else:
                    logger.warning(f"⚠️ Guild {guild_id} not found.")
                cursor=get_cursor()
                cursor.execute("DELETE FROM user_states WHERE user_id = %s", (user_id,))
                cnx.commit()
                cursor.close()

            # removed expired oauth states from the database
            five_minutes_ago = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=15)
            cursor=get_cursor()
            cursor.execute("SELECT * FROM user_states WHERE timestamp < %s", (five_minutes_ago,))
            results=cursor.fetchall()
            cursor.close()
            #if not results:
            #    print(f"No cleanup to do for the state table")
            for result in results:
                logger.debug(f"Removing {result} at {datetime.datetime.now()}")
                cursor=get_cursor()
                cursor.execute("DELETE FROM user_states WHERE timestamp < %s", (five_minutes_ago,))
                cnx.commit()
                cursor.close()
                state = result[0]
                user_id = result[1]
                try:
                    cursor=get_cursor()
                    cursor.execute("SELECT message_id FROM auth_messages WHERE state = %s", (state,))
                    msg_result = cursor.fetchone()
                    cursor.fetchall()
                    cursor.close()
                except Exception:
                    logger.error(f"Error updating expired link in message {state}")
                if msg_result:
                    message_id = msg_result[0]
                    try:
                        user = await self.fetch_user(user_id)
                        dm_channel = user.dm_channel
                        if dm_channel:
                            message = await dm_channel.fetch_message(message_id)
                            new_content = "[🔗 Link Expired]\nuse command !auth to request a new link"
                            await message.edit(content=new_content)
                            logger.info(f"Link expired message updated {message_id}")
                        else:
                            logger.warning(f"Unable to DM {user.name}")
                    except discord.HTTPException as e:
                        # Message deleted / user gone / DMs closed: nothing more to do for this link.
                        logger.warning(f"Could not mark link expired for user {user_id} (message {message_id}): {e}")
                else:
                    logger.warning(f"Message {state} not found")
                try:
                    cursor=get_cursor()
                    cursor.execute("DELETE FROM auth_messages where state = %s", (state,))
                    cnx.commit()
                    cursor.close()
                except Exception:
                    logger.error(f"Error removing {state} from auth_messages")
            # --- Event role periodic scan ---
            cursor = get_cursor()
            cursor.execute("SELECT guild_id, event_id, role_id FROM server_event_roles")
            event_configs = cursor.fetchall()
            cursor.close()

            for guild_id, event_id, role_id in event_configs:
                # Read the guild and its members from the gateway-populated cache rather
                # than the REST API. fetch_guild/fetch_member issue an HTTP request per
                # attendee on every 60s pass, which saturates Discord's per-route rate
                # limit as the attendee list grows; get_guild/get_member are in-memory
                # lookups (no HTTP). Requires intents.members, which this bot enables.
                guild = self.get_guild(guild_id)
                if not guild:
                    continue

                role = discord.utils.get(guild.roles, id=role_id)
                if not role:
                    continue

                cursor = get_cursor()
                cursor.execute(
                    build_event_attendee_query("SELECT DISTINCT ua.discord_user_id"),
                    (event_id,),
                )
                attendee_ids = [row[0] for row in cursor.fetchall()]
                cursor.close()

                for discord_id in attendee_ids:
                    # Prefer the gateway-populated cache (no HTTP), so a steady state where
                    # everyone already holds the role costs zero requests.
                    member = guild.get_member(discord_id)
                    if member is None:
                        # Cache miss: they may still be in the guild (joined before registering,
                        # or their join was missed around a reconnect). Confirm with a single
                        # REST fetch, throttled by a negative cache. We deliberately do NOT use
                        # guild.query_members here: it shares discord.py's chunk-request
                        # machinery and deadlocks against the gateway's automatic guild
                        # re-chunking (startup + every reconnect), which froze this whole loop
                        # for hours. fetch_member is plain REST and can't collide.
                        member = await self._fetch_attendee(guild, guild_id, discord_id)
                        if member is None:
                            continue
                    if role in member.roles:
                        continue
                    try:
                        await member.add_roles(role)
                        await self.log_message(guild_id, f"✅ Assigned event role {role.name} to {member.display_name}.")
                        await self._announce_event_role(guild, member, role, event_id)
                        logger.info(f"✅ Assigned event role {role.name} to {member.display_name} in {guild.name}")
                    except (discord.Forbidden, discord.HTTPException) as e:
                        logger.error(f"Failed to assign event role to {discord_id}: {e}")

        except mysql.connector.Error as e:
            logger.critical(f"Fatal DB error in check_user_states, exiting: {e}")
            os._exit(1)

    async def _fetch_attendee(self, guild, guild_id, discord_id):
        """Resolve an event attendee missing from the member cache, via one throttled REST fetch.

        Used by the event scan when ``get_member`` misses. A negative cache
        (``self._event_absent``, keyed by ``(guild_id, discord_id)`` with a
        ``EVENT_ABSENT_TTL``-second lifetime) stops genuinely-not-in-guild attendees from being
        re-fetched every 60s pass — that per-attendee REST scan was the original 429 storm. A
        member who later joins (even with a missed gateway event) is re-checked once the entry
        expires, so they still get their role within a bounded delay.

        @param guild_id: the guild the attendee is being checked against (cache key, not just
            ``guild.id``, so the same person can be absent from one event guild yet present in
            another).
        @returns: the ``discord.Member`` if they are in the guild, else ``None``.
        """
        key = (guild_id, discord_id)
        last_absent = self._event_absent.get(key)
        if last_absent is not None and time.monotonic() - last_absent < EVENT_ABSENT_TTL:
            return None  # recently confirmed absent — skip the REST call this pass
        try:
            member = await guild.fetch_member(discord_id)
        except discord.NotFound:
            self._event_absent[key] = time.monotonic()  # not in the guild; throttle re-checks
            return None
        except (discord.Forbidden, discord.HTTPException) as e:
            logger.warning(f"fetch_member failed for {discord_id} in {guild.name}: {e}")
            return None
        self._event_absent.pop(key, None)  # present after all — clear any stale absent mark
        return member

    @check_user_states.before_loop
    async def before_check_user_states(self):
        """ Wait until bot is ready before running the loop """
        await self.wait_until_ready()

    async def on_message(self, message):
        if message.author.id == self.user.id:
            return
        try:
            if message.content.startswith('!help'):
<<<<<<< HEAD
                if isinstance(message.author, discord.Member):
                    if message.author.guild_permissions.administrator:
                        await message.reply("!help to show this list of commands.\n!role to configure what role MESBot will assign to verified members.(Available only to admins)\n!id <user id> to identify name and membership number for a verified member.\n!auth to reauthenticate to the portal, this will extend or create your login token. \n!expire will delete your login token \n !setlog <channel name> to set the logging channel for the bot.(Available only to admins) \n!setver <#channel> to set the channel where verification welcomes are posted.(Available only to admins) \n Please visit https://www.modernenigmasociety.org/mesbot-documentation/ for more information.\n!setevent <event_id> <role> to configure event role assignment (admin). !clearevent to remove the event configuration (admin).")
                else:
                    await message.reply("!help to show this list of commands.\n!id <user id> to identify name and membership for a verified member\n!auth to reauthenticate to the portal, this will extend or create your login token. \n!expire will delete your login token \n Please visit https://www.modernenigmasociety.org/mesbot-documentation/ for more information.")
=======
                # Non-admin members in a server used to get no reply at all.
                if isinstance(message.author, discord.Member) and message.author.guild_permissions.administrator:
                    await message.reply(HELP_TEXT_ADMIN)
                else:
                    await message.reply(HELP_TEXT_MEMBER)
>>>>>>> 2b40e04aff45254eada6a8d35b48e0e781d11175
            if message.content.startswith('!auth'):
                if isinstance(message.author, discord.Member):
                    #do something here to authenticate the user like on_join
                    await self.on_member_join(message.author)
                    return
                else:
                    guild = None
                    parts = message.content.split(" ",1)
                    if len(parts) < 2:
                        await message.reply("❌ You must specify a server name or server id with this command. e.g. !auth Modern Enigma Society")
                        return
                    else:
                        server=parts[1].strip()
                        server_id = parse_discord_id(server)
                        if server_id is not None:
                            try:
                                guild = await self.fetch_guild(server_id)
                            except discord.HTTPException:
                                # Unknown or inaccessible id: same reply as an unknown name.
                                guild = None
                        else:
                            for g in self.guilds:
                                if g.name.lower() == server.lower():
                                    guild = g
                                    break
                        if not guild:
                            await message.reply("❌ Guild not found.")
                            return
                        try:
                            member = await guild.fetch_member(message.author.id)
                            await self.on_member_join(member)
                        except Exception:
                            await message.reply(f"❌ You are not a member of {guild.name}")
                            logger.warning(f"Unable to find member {message.author.id} on server {guild.name}")

            if message.content.startswith('!expire'):
                #delete the user token from user_authorizations
                cursor=get_cursor()
                user_id = message.author.id
                try:
                    cursor.execute("DELETE FROM user_authorizations WHERE discord_user_id = %s", (user_id,))
                    cnx.commit()
                    await message.reply("✅ Token removed, please use !auth to get a new token.")
                except Exception:
                    await message.reply("❌ Token not found.")
                cursor.close()
                return
            if message.content.startswith('!id'):
                cursor=get_cursor()
                cursor.execute("SELECT discord_user_id FROM user_authorizations WHERE discord_user_id = %s", (message.author.id,))
                author=cursor.fetchone()
                cursor.fetchall()
                if not author:
                    await message.reply("Only verified members can use this command.")
                    return
                parts = message.content.split(maxsplit=1)
                if len(parts) < 2:
                    await message.reply("Please specify a user id to identify.")
                else:
                    user_id = parse_discord_id(parts[1])
                    if user_id is None:
                        await message.reply("❌ Please provide a numeric Discord user ID.")
                        return
                    cursor=get_cursor()
                    cursor.execute("SELECT access_token FROM user_authorizations WHERE discord_user_id = %s", (user_id,))
                    auth_result = cursor.fetchone()
                    cursor.fetchall()
                    if auth_result:
                        cursor.execute("""
                            SELECT firstName, lastName FROM `mes-portal`.User
                            WHERE membershipNumber = (SELECT access_token FROM user_authorizations WHERE discord_user_id = %s)
                        """, (user_id,))
                        user_result = cursor.fetchone()
                        cursor.fetchall()
                        cursor.close()
                        await message.reply(f"User id: {user_id} is {user_result} {auth_result}")
                        return
                    else:
                        await message.reply(f"User id: {user_id} not found")
                        return

            if message.content.startswith('!role'):
                if message.guild is None:
                    await message.reply("❌ This command cannot be used in DMs.")
                    return
                if not message.author.guild_permissions.administrator:
                    await message.reply("❌ You must be an administrator to use this command.")
                    return
                parts = message.content.split(maxsplit=1)
                if len(parts) < 2:
                    cursor=get_cursor()
                    cursor.execute("SELECT role_id from server_roles WHERE guild_id = %s", (message.guild.id,))
                    role_data = cursor.fetchone()
                    cursor.fetchall()
                    if role_data:
                        role = discord.utils.get(message.guild.roles, id=role_data[0])
                        if role:
                            await message.reply(f"Current assigned member role is '{role.name}'")
                            return
                    await message.reply("Please specify a role ID or name")
                    cursor.close()
                    return

                command, role_input = parts[0], parts[1]

                role = None
                try:
                    role_id = int(role_input)
                    role = discord.utils.get(message.guild.roles, id=role_id)
                except ValueError:
                    #if not a value try matching by name
                    role = discord.utils.get(message.guild.roles, name=role_input)

                if role:
                    guild_id = message.guild.id
                    role_id = role.id
                    cursor=get_cursor()
                    try:
                        cursor.execute(
                                "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE) "
                                "ON DUPLICATE KEY UPDATE role_id = %s, active = TRUE",
                                (guild_id, role_id, role_id)
                        )
                        cnx.commit()
                        await message.reply(f"Role found: {role.name} (ID: {role.id})")
                    except mysql.connector.Error as err:
                        logger.error(f"Database Error: {err}")
                        await message.reply("❌ An error occurred while saving the role.")
                    cursor.close()

                else:
                    logger.warning(f"No matching role {role_input} found.")
                    await message.reply("No matching role found.")

            if message.content.startswith('!setlog'):
                # command to set logging channel for the server
                if message.guild is None:
                    await message.reply("❌ This command cannot be used in DMs.")
                    return
                if not message.author.guild_permissions.administrator:
                    await message.reply("❌ You must be an administrator to use this command.")
                    return
                if isinstance(message.channel, discord.DMChannel):
                    await message.reply("❌ This command cannot be used in DMs.")
                    return
                parts = message.content.split(maxsplit=1)
                guild_id = message.guild.id
                channel_id = message.channel.id
                if len(parts) < 2:
                    cursor=get_cursor()
                    cursor.execute("""
                        INSERT INTO server_logging (guild_id, channel_id)
                        VALUES (%s, %s)
                        ON DUPLICATE KEY UPDATE channel_id = VALUES(channel_id)
                    """, (guild_id, channel_id))
                    cnx.commit()
                    await self.log_message(guild_id, f"Logging channel set to {channel_id}")
                    logger.info(f"Logging channel set to {channel_id} on server {guild_id}")
                    # send a log
                    return
                else:
                    if message.channel_mentions:
                        channel_id = message.channel_mentions[0].id
                        if channel_id:
                            cursor=get_cursor()
                            cursor.execute("""
                                INSERT INTO server_logging (guild_id, channel_id)
                                VALUES (%s, %s)
                                ON DUPLICATE KEY UPDATE channel_id = VALUES(channel_id)
                            """, (guild_id, channel_id))
                            cnx.commit()
                            cursor.close()
                            # send a log
                            await self.log_message(guild_id, f"Logging channel set to {channel_id}")
                            logger.info(f"Logging channel set to {channel_id} on server {guild_id}")
                            return
                        else:
                            await message.reply("❌ Could not find channel {parts[1]}.")
                    else:
                        await message.reply(f"❌ Could not find a channel mention in '{parts[1]}'.")
                        return
            if message.content.startswith('!setver'):
                if message.guild is None:
                    await message.reply("❌ This command cannot be used in DMs.")
                    return
                if not message.author.guild_permissions.administrator:
                    await message.reply("❌ You must be an administrator to use this command.")
                    return
                if isinstance(message.channel, discord.DMChannel):
                    await message.reply("❌ This command cannot be used in DMs.")
                    return

                parts = message.content.split(maxsplit=1)
                guild_id = message.guild.id
                if len(parts) < 2 or not message.channel_mentions:
                    await message.reply("❌ Please mention a channel. Example: `!setver #verification`")
                    return

                channel_id = message.channel_mentions[0].id
                cursor = get_cursor()
                try:
                    cursor.execute("""
                        INSERT INTO server_verification (guild_id, channel_id)
                        VALUES (%s, %s)
                        ON DUPLICATE KEY UPDATE channel_id = VALUES(channel_id)
                    """, (guild_id, channel_id))
                    cnx.commit()
                    await message.reply(f"✅ Verification channel set to <#{channel_id}>")
                except mysql.connector.Error as err:
                    logger.error(f"Database Error: {err}")
                    await message.reply("❌ Failed to save verification channel.")
                finally:
                    cursor.close()
                return

            if message.content.startswith('!setevent'):
                if message.guild is None:
                    await message.reply("❌ This command cannot be used in DMs.")
                    return
                if not message.author.guild_permissions.administrator:
                    await message.reply("❌ You must be an administrator to use this command.")
                    return
                if isinstance(message.channel, discord.DMChannel):
                    await message.reply("❌ This command cannot be used in DMs.")
                    return
                parts = message.content.split(maxsplit=2)
                if len(parts) < 3:
                    # Show current config
                    cursor = get_cursor()
                    cursor.execute(
                        "SELECT event_id, role_id FROM server_event_roles WHERE guild_id = %s",
                        (message.guild.id,)
                    )
                    config = cursor.fetchone()
                    cursor.fetchall()
                    cursor.close()
                    if config:
                        role = discord.utils.get(message.guild.roles, id=config[1])
                        role_name = role.name if role else f"<deleted role {config[1]}>"
                        await message.reply(f"Current event: ID {config[0]}, role '{role_name}'")
                    else:
                        await message.reply("No event configured. Use `!setevent <event_id> <role name or ID>`")
                    return
                _, event_id_str, role_input = parts
                try:
                    event_id = int(event_id_str)
                except ValueError:
                    await message.reply("❌ Event ID must be a number.")
                    return
                role = None
                try:
                    role_id = int(role_input)
                    role = discord.utils.get(message.guild.roles, id=role_id)
                except ValueError:
                    role = discord.utils.get(message.guild.roles, name=role_input)
                if not role:
                    await message.reply(f"❌ No matching role '{role_input}' found.")
                    return
                cursor = get_cursor()
                try:
                    cursor.execute(
                        "INSERT INTO server_event_roles (guild_id, event_id, role_id) VALUES (%s, %s, %s) "
                        "ON DUPLICATE KEY UPDATE event_id = %s, role_id = %s",
                        (message.guild.id, event_id, role.id, event_id, role.id)
                    )
                    cnx.commit()
                    await message.reply(f"✅ Event {event_id} configured with role '{role.name}'.")
                except mysql.connector.Error as err:
                    logger.error(f"Database Error: {err}")
                    await message.reply("❌ An error occurred while saving the event configuration.")
                finally:
                    cursor.close()
                return

            if message.content.startswith('!clearevent'):
                if message.guild is None:
                    await message.reply("❌ This command cannot be used in DMs.")
                    return
                if not message.author.guild_permissions.administrator:
                    await message.reply("❌ You must be an administrator to use this command.")
                    return
                if isinstance(message.channel, discord.DMChannel):
                    await message.reply("❌ This command cannot be used in DMs.")
                    return
                cursor = get_cursor()
                try:
                    cursor.execute("DELETE FROM server_event_roles WHERE guild_id = %s", (message.guild.id,))
                    cnx.commit()
                    await message.reply("✅ Event role configuration removed.")
                except mysql.connector.Error as err:
                    logger.error(f"Database Error: {err}")
                    await message.reply("❌ An error occurred while removing the event configuration.")
                finally:
                    cursor.close()
                return

        except mysql.connector.Error as e:
            logger.error(f"DB error in on_message from {message.author.id}: {e}")
            return



    async def on_member_join(self, member):
        try:
            # check if user is authorized
            cursor=get_cursor()
            cursor.execute(
                    "SELECT last_authorized FROM user_authorizations WHERE discord_user_id = %s",
                    (member.id,)
            )
            result = cursor.fetchone()
            cursor.fetchall()
            cursor.close()
            if result:
                last_authorized = result[0]
                if last_authorized:
                    # user with authorized no need for oauth
                    cursor=get_cursor()
                    cursor.execute("SELECT role_id FROM server_roles WHERE guild_id = %s", (member.guild.id,))
                    role_data = cursor.fetchone()
                    cursor.fetchall()
                    cursor.close()
                    if role_data:
                        role = discord.utils.get(member.guild.roles, id=role_data[0])
                        if role:
                            try:
                                await member.add_roles(role)
                                # === Get user_result and auth_result ===
                                cursor = get_cursor()
                                cursor.execute("SELECT access_token FROM user_authorizations WHERE discord_user_id = %s", (member.id,))
                                auth_row = cursor.fetchone()
                                cursor.fetchall()
                                if auth_row and auth_row[0]:
                                    cursor.execute("""
                                        SELECT firstName, lastName, membershipNumber, nickname
                                        FROM `mes-portal`.User
                                        WHERE membershipNumber = %s
                                    """, (auth_row[0],))
                                    user_row = cursor.fetchone()
                                    cursor.fetchall()
                                    cursor.close()
                                    if user_row:
                                        # Public messages honor the member's preferred name (handbook);
                                        # internal logs keep the legal name for moderation.
                                        display_name = format_member_name(user_row[0], user_row[1], user_row[3])
                                        legal_name = f"{user_row[0]} {user_row[1]}"
                                        auth_result = f"({user_row[2]})"
                                    else:
                                        display_name = ""
                                        legal_name = ""
                                        auth_result = ""
                                else:
                                    display_name = ""
                                    legal_name = ""
                                    auth_result = ""
                                welcome_text = f"Welcome {member.mention} {display_name} {auth_result} membership verified!"
                                log_text = f"Welcome {member.mention} {legal_name} {auth_result} membership verified!"
                                try:
                                    await member.send(f"You've been assigned the role '{role.name}' on server '{member.guild.name}' automatically via your stored token.")
                                except (discord.Forbidden, discord.HTTPException) as e:
                                    # The role is already added; a DM failure must not read as a role failure.
                                    await self.notify_dm_failure(member.guild.id, member, "the role-assigned notice", e)
                                ver_channel_id = await self.get_ver_channel(member.guild.id)
                                if ver_channel_id:
                                    guild = await self.fetch_guild(member.guild.id)
                                    ver_channel = await guild.fetch_channel(ver_channel_id) if guild else None
                                    if ver_channel:
                                        await ver_channel.send(welcome_text)
                                    else:
                                        # Verification channel deleted
                                        await self.log_message(member.guild.id, f"⚠️ Verification channel {ver_channel_id} no longer exists!")
                                await self.log_message(member.guild.id,log_text)
                            except Exception as e:
                                logger.error(f"Error assigning role to {member.name} on {member.guild.name}: {e}")
                                await self.log_message(member.guild.id,f"Error: Unable to assign {member.name} role {role.name}: {e}")
                        else:
                            logger.warning(f"Unable to locate role id {role_data[0]} in server {member.guild.name}")
                            await self.log_message(member.guild.id,f"Error: Unable to load role id {role_data[0]}")
                    else:
                        logger.warning(f"Unable to load role from database for server {member.guild.name}")
                        await self.log_message(member.guild.id,f"Unable to load role from database. Please check that a role is configured correctly.")
                    await self.assign_event_role(member)
                    return
            else:
                # user has no token
                # redirect to auth
                state = str(uuid.uuid4())
                cursor=get_cursor()
                cursor.execute(
                    "INSERT INTO user_states (state, user_id, guild_id, timestamp) VALUES (%s, %s, %s, %s)",
                    (state, member.id, member.guild.id, datetime.datetime.now())
                )
                cnx.commit()
                cursor.close()
                logger.debug(f"Wrote state into state table with user_id {member.id} and guild id {member.guild.id} at {datetime.datetime.now()}")
                auth_url = f"https://discord.modernenigmasociety.org/oauth/authorize?state={state}"
                try:
                    message = await member.send(f"If you are an MES member, this bot is setup to automatically validate your membership and give you full access to MES discord servers.\nPlease authenticate with our service by clicking here: {auth_url}\nThis link expires after 15 minutes, and you can use the !auth command to generate a new link.\nIf you have questions or are interested in joining one of our LARPs, you can ask questions and get advice in the welcome room without verification or membership. https://discord.gg/dEudtugYdM")
                except (discord.Forbidden, discord.HTTPException) as e:
                    await self.notify_dm_failure(member.guild.id, member, "the verification link", e, "then run !auth again")
                    return
                # Store message_id and state
                cursor=get_cursor()
                cursor.execute("""
                    INSERT INTO auth_messages (state, message_id, timestamp)
                    VALUES (%s, %s, %s)
                    """, (state, message.id, datetime.datetime.now()))
                cnx.commit()
                cursor.close()
        except mysql.connector.Error as e:
            logger.error(f"DB error in on_member_join for {member.id}: {e}")
            return

    def _deactivate_if_departed(self, guild_id):
        """Mark a guild inactive when Discord reports it missing AND the gateway cache agrees.

        Called when the daily run cannot find a guild. A 404 alone is not trusted: if the cache
        still holds the guild the bot is evidently still in it, so this only logs and the guild is
        retried next run. Nothing is deleted. DB errors propagate (see :func:`deactivate_guild`).

        @param guild_id: Guild the daily run failed to find.
        @see deactivate_guild
        """
        if self.get_guild(guild_id) is None:
            deactivate_guild(guild_id)
        else:
            logger.warning(f"Guild id {guild_id} not found by fetch but still cached; not deactivating")

    def _reactivate_cached_guilds(self):
        """Reactivate every inactive guild the gateway cache still holds (a rejoin while offline).

        Selects `server_roles` rows with `active = FALSE` and reactivates those for which
        `self.get_guild()` returns a guild. Run after `wait_until_ready`, so the cache is
        populated. DB errors propagate.

        @returns List of guild ids that were reactivated.
        @see reactivate_guild
        """
        cursor = get_cursor()
        try:
            cursor.execute("SELECT guild_id FROM server_roles WHERE active = FALSE")
            inactive_ids = [row[0] for row in cursor.fetchall()]
        finally:
            cursor.close()
        return [gid for gid in inactive_ids
                if self.get_guild(gid) is not None and reactivate_guild(gid)]

    async def on_guild_remove(self, guild):
        """Mark a guild inactive (keeping its configuration) when the bot is removed from it.

        DB errors are logged and swallowed, like :meth:`on_member_join`; the daily run marks any
        guild this misses.

        @param guild: The guild the bot left or was removed from.
        @see deactivate_guild
        """
        try:
            deactivate_guild(guild.id)
        except mysql.connector.Error as e:
            logger.error(f"DB error in on_guild_remove for {guild.id}: {e}")

    async def on_guild_join(self, guild):
        """Reactivate a guild's stored configuration when the bot is (re)added to it.

        DB errors are logged and swallowed, as in :meth:`on_guild_remove`; the daily run
        reactivates any guild this misses.

        @param guild: The guild the bot joined.
        @see reactivate_guild
        """
        try:
            reactivate_guild(guild.id)
        except mysql.connector.Error as e:
            logger.error(f"DB error in on_guild_join for {guild.id}: {e}")

    async def notify_dm_failure(self, guild_id, member, what, error, retry_hint=""):
        """Log a failed member DM to the server log and post it to the guild's logging channel.

        @param guild_id: Guild whose logging channel receives the message.
        @param member: The member the DM was addressed to.
        @param what: Short noun phrase for what failed to send, e.g. "the role-removal notice".
        @param error: The exception raised by ``member.send``.
        @param retry_hint: Optional advice clause, see :func:`format_dm_failure_message`.

        Example::

            except discord.Forbidden as e:
                await self.notify_dm_failure(guild.id, member, "the verification link", e)
        """
        logger.error(f"Could not DM {what} to {member.id}: {error}")
        try:
            await self.log_message(guild_id, format_dm_failure_message(member.display_name, member.id, what, error, retry_hint))
        except Exception as e:
            # Reporting is best-effort; it must never abort the caller's flow (e.g. clearing a flag).
            logger.error(f"Could not post DM failure for {member.id} to logging channel in guild {guild_id}: {e}")

    async def log_message(self, guild_id, message):
        """Post ``message`` to the guild's configured logging channel, best-effort.

        Reporting must never take down the work being reported on: this is called from the
        background loops and event handlers, so a Discord failure here (the bot can't see or
        post in the channel, the channel or guild was deleted, a 5xx) is recorded in the server
        log at warning level and swallowed. Database errors are NOT swallowed — they propagate
        so the callers' fatal-DB handling still sees them.

        @param guild_id: Guild whose ``server_logging`` channel receives the message.
        @param message: Text to post. Only its first 200 characters appear in failure log lines.
        @returns None always; delivery is not guaranteed.

        Example::

            await self.log_message(guild.id, f"Removed role {role.name} from {member.name}.")

        @see notify_dm_failure
        """
        cursor=get_cursor()
        cursor.execute("SELECT channel_id FROM server_logging WHERE guild_id = %s", (guild_id,))
        result = cursor.fetchone()
        cursor.close()
        if not result:
            logger.warning(f"⚠️ No logging channel set for guild {guild_id}.")
            return
        channel_id=result[0]
        try:
            guild = await self.fetch_guild(guild_id)
            if not guild:
                logger.warning(f"⚠️ Guild {guild_id} not found.")
                return
            log_channel = await guild.fetch_channel(channel_id)
            if not log_channel:
                logger.warning(f"⚠️ Logging channel {channel_id} not found in guild {guild_id}.")
                return
            await log_channel.send(message)
        except discord.HTTPException as e:
            # Forbidden and NotFound are HTTPException subclasses.
            logger.warning(
                f"⚠️ Could not post to logging channel {channel_id} in guild {guild_id} "
                f"({type(e).__name__}: {e}). Message was: {message[:200]!r}"
            )

    async def get_ver_channel(self, guild_id: int):
        """Returns verification channel ID or None"""
        cursor = get_cursor()
        try:
            cursor.execute("SELECT channel_id FROM server_verification WHERE guild_id = %s", (guild_id,))
            result = cursor.fetchone()
            return result[0] if result else None
        finally:
            cursor.close()

    async def _announce_event_role(self, guild, member, role, event_id):
        """Post a public "now has the role" note in the verification channel on event-role grant.

        Names both the role and the event (``mes-portal.PortalEvent.name``). Lands in the same
        channel as the membership-verified welcome (``get_ver_channel`` -> ``server_verification``).
        Best-effort and self-contained: it swallows its own errors so a missing/forbidden channel
        can never break — or get mis-logged as a failure of — the role assignment that calls it.

        @param guild: the guild the role was granted in.
        @param member: the member who just received the event role.
        @param role: the event role (its ``name`` is shown in the message).
        @param event_id: the PortalEvent id, resolved to the event name for the message.
        """
        try:
            ver_channel_id = await self.get_ver_channel(guild.id)
            if not ver_channel_id:
                return
            channel = guild.get_channel(ver_channel_id) or await guild.fetch_channel(ver_channel_id)
            if not channel:
                return
            cursor = get_cursor()
            cursor.execute("SELECT name FROM `mes-portal`.PortalEvent WHERE id = %s", (event_id,))
            row = cursor.fetchone()
            cursor.close()
            event_name = row[0] if row else "the event"
            await channel.send(
                f"🎉 {member.mention} now has the **{role.name}** role for **{event_name}** — see you there!"
            )
        except (discord.Forbidden, discord.HTTPException) as e:
            logger.warning(f"Could not announce event role for {member.id} in {guild.name}: {e}")

    async def assign_event_role(self, member: discord.Member):
        """Assign the event role to a member if they are a registered event attendee.

        Checks server_event_roles for this guild's configured event, then verifies the
        member has a registration in mes-portal.EventAttendee for that event, matched by the
        portal-resolved account (EventAttendee.user_id) or, as a fallback, by the typed
        membership number (see EVENT_ATTENDEE_MATCH_SQL).
        Does nothing if no event is configured for this guild, the role is already
        assigned, or the member has not completed OAuth verification.

        @param member: The guild member to check and potentially assign the event role.
        @see check_user_states
        """
        cursor = get_cursor()
        cursor.execute(
            "SELECT event_id, role_id FROM server_event_roles WHERE guild_id = %s",
            (member.guild.id,)
        )
        config = cursor.fetchone()
        cursor.fetchall()
        cursor.close()
        if not config:
            return
        event_id, role_id = config

        role = discord.utils.get(member.guild.roles, id=role_id)
        if not role or role in member.roles:
            return

        cursor = get_cursor()
        cursor.execute(
            build_event_attendee_query("SELECT 1", "AND ua.discord_user_id = %s", "LIMIT 1"),
            (event_id, member.id),
        )
        is_attendee = cursor.fetchone()
        cursor.fetchall()
        cursor.close()

        if is_attendee:
            try:
                await member.add_roles(role)
                await self.log_message(member.guild.id, f"✅ Assigned event role {role.name} to {member.display_name}.")
                await self._announce_event_role(member.guild, member, role, event_id)
                logger.info(f"✅ Assigned event role {role.name} to {member.display_name} in {member.guild.name}")
            except (discord.Forbidden, discord.HTTPException) as e:
                logger.error(f"Failed to assign event role to {member.id}: {e}")
                await self.log_message(member.guild.id, f"❌ Failed to assign event role to {member.display_name}: {e}")


intents=discord.Intents.default()
intents.members = True
intents.message_content = True
intents.guilds = True

try:
  cnx = db_connect()
except mysql.connector.Error as err:
  if err.errno == errorcode.ER_ACCESS_DENIED_ERROR:
    logger.critical("Something is wrong with your user name or password")
  elif err.errno == errorcode.ER_BAD_DB_ERROR:
    logger.critical("Database does not exist")
  else:
    logger.critical(err)

#cursor=cnx.cursor()

if __name__ == "__main__":
    client = MyClient(intents=intents)
    client.run(os.getenv('TOKEN'))
