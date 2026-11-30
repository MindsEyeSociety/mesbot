<<<<<<< HEAD
"""Integration tests: six end-to-end flows (FR-07 to FR-14, AC-06 to AC-12).

They run against a real MySQL 8 service container loaded with mesbot's schema and the mes-portal
tables (``tests/contracts/mysql_schema.sql``). The portal is a stub HTTP server, the web side runs
through the Flask test client, and Discord is replaced by fakes shaped like discord.py objects
(``MagicMock(spec=discord.Member)`` and so on). No live Discord, portal or production database.

All tests carry the ``integration`` marker and skip, with a reason, when
``MESBOT_TEST_MYSQL_HOST`` is not set (the CI ``integration-tests`` job sets it).
"""
import datetime
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import discord

import main
import server
import support_db
import support_portal as sp

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not support_db.mysql_configured(),
        reason="needs the MySQL 8 service container (set MESBOT_TEST_MYSQL_HOST); runs in the integration-tests CI job",
    ),
]

GUILD_ID, ROLE_ID, EVENT_ROLE_ID = 1001, 3001, 3002
USER_ID, MEMBER_NO, PORTAL_USER_ID, EVENT_ID = 2001, "US0000000001", 10, 5
STATE = "state-flow"
LOG_CH, VER_CH = 4001, 4002


# --- fixtures -----------------------------------------------------------------------------------

@pytest.fixture
def db(monkeypatch):
    cnx = support_db.connect_real()
    support_db.load_schema(cnx)
    monkeypatch.setattr(main, "cnx", cnx)
    monkeypatch.setattr(server, "cnx", cnx)
    monkeypatch.setattr(os, "_exit", lambda code: (_ for _ in ()).throw(RuntimeError(f"os._exit({code})")))
    yield cnx
    cnx.close()


def rows(db, sql, params=()):
    cur = db.cursor()
    cur.execute(sql, params)
    out = cur.fetchall()
    cur.close()
    return out


def run(db, sql, params=()):
    cur = db.cursor()
    cur.execute(sql, params)
    cur.close()


def utc_naive_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def seed_state(db, state=STATE, user_id=USER_ID, guild_id=GUILD_ID):
    run(db, "INSERT INTO user_states (state, user_id, guild_id, timestamp) VALUES (%s, %s, %s, %s)",
        (state, user_id, guild_id, utc_naive_now()))


def seed_portal_user(db, expiration=None, number=MEMBER_NO):
    exp = expiration or (datetime.date.today() + datetime.timedelta(days=200))
    run(db, "INSERT INTO `mes-portal`.User (id, firstName, lastName, nickname, emailAddress, membershipNumber, "
            "membershipExpiration) VALUES (%s, 'Synthetic', 'Member', NULL, 'synthetic@example.invalid', %s, %s)",
        (PORTAL_USER_ID, number, exp))


def seed_authorization(db, user_id=USER_ID, number=MEMBER_NO):
    run(db, "INSERT INTO user_authorizations (discord_user_id, last_authorized, access_token) "
            "VALUES (%s, NOW(), %s)", (user_id, number))


def seed_server_role(db, guild_id=GUILD_ID, role_id=ROLE_ID):
    run(db, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE)", (guild_id, role_id))
=======
"""Integration tests: six end-to-end flows (FR-07 to FR-13, AC-06 to AC-11).

Real MySQL 8 (the CI service container, schema from tests/contracts/mysql_schema.sql), the
portal as a local stub HTTP server, the web side through the Flask test client, and Discord
replaced by fakes at the discord.py object level (``MagicMock(spec=discord.Member)`` and
friends). No live Discord, portal or production database is ever contacted. On a PC with no
MySQL these tests skip with a reason; the integration-tests and coverage jobs set
MESBOT_REQUIRE_MYSQL=1 so there an unreachable database fails them.

All data is synthetic.
"""
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import main
import portal_stub
import server

pytestmark = pytest.mark.integration

BOT_ID = 100
GUILD_ID = 7001
OTHER_GUILD_ID = 7002
USER_ID = 8001
ROLE_ID = 9001
EVENT_ROLE_ID = 9002
EVENT_ID = 55
LOG_CHANNEL_ID = 555
VER_CHANNEL_ID = 556
MEMBERSHIP_NUMBER = "US0000000001"


# ----------------------------------------------------------------------------------- fakes

def make_role(role_id, name):
    role = MagicMock(spec=discord.Role, name=f"role<{role_id}>")
    role.id = role_id
    role.name = name
    return role


def make_channel(channel_id):
    channel = MagicMock(spec=discord.TextChannel, name=f"channel<{channel_id}>")
    channel.id = channel_id
    channel.send = AsyncMock(name="send")
    return channel


def make_member(member_id, guild, roles=(), name="Synthetic Member"):
    member = MagicMock(spec=discord.Member, name=f"member<{member_id}>")
    member.id = member_id
    member.name = name
    member.display_name = name
    member.mention = f"<@{member_id}>"
    member.guild = guild
    member.roles = list(roles)

    async def add_roles(*roles, **kw):
        member.roles.extend(r for r in roles if r not in member.roles)

    async def remove_roles(*roles, **kw):
        member.roles = [r for r in member.roles if r not in roles]

    member.add_roles = AsyncMock(side_effect=add_roles, name="add_roles")
    member.remove_roles = AsyncMock(side_effect=remove_roles, name="remove_roles")
    member.send = AsyncMock(return_value=SimpleNamespace(id=900001), name="send")
    return member


def _not_found(what="Unknown"):
    response = MagicMock()
    response.status = 404
    response.reason = "Not Found"
    return discord.NotFound(response, {"code": 10004, "message": what})


async def _agen(items):
    for item in items:
        yield item


def make_guild(guild_id, roles, channels=()):
    guild = MagicMock(spec=discord.Guild, name=f"guild<{guild_id}>")
    guild.id = guild_id
    guild.name = f"Guild {guild_id}"
    guild.roles = list(roles)
    guild._members = {}
    chans = {c.id: c for c in channels}

    def add_member(member):
        guild._members[member.id] = member
        member.guild = guild
        return member

    async def fetch_member(member_id):
        if member_id not in guild._members:
            raise _not_found("Unknown Member")
        return guild._members[member_id]

    async def fetch_channel(channel_id):
        if channel_id not in chans:
            raise _not_found("Unknown Channel")
        return chans[channel_id]

    guild.add_member = add_member
    guild.get_member = lambda member_id: guild._members.get(member_id)
    guild.fetch_member = AsyncMock(side_effect=fetch_member, name="fetch_member")
    guild.fetch_channel = AsyncMock(side_effect=fetch_channel, name="fetch_channel")
    guild.get_channel = lambda channel_id: chans.get(channel_id)
    guild.fetch_members = lambda *a, **k: _agen(list(guild._members.values()))
    return guild


class FakeClient(main.MyClient):
    """The bot's real handlers and loops on top of fake Discord state.

    Skips ``discord.Client.__init__`` (no gateway, no event loop plumbing) and answers the
    client calls the handlers make (``get_guild``, ``fetch_guild``, ``fetch_user`` ...) from the
    fake guilds. Every method under test is mesbot's own.
    """

    user = SimpleNamespace(id=BOT_ID)

    def __init__(self, guilds):  # noqa: D107 - deliberately not calling super().__init__
        self._fake_guilds = {g.id: g for g in guilds}
        self._event_absent = {}
        self.check_user_states_task = None
        self.users = {}

    @property
    def guilds(self):
        return list(self._fake_guilds.values())

    def get_guild(self, guild_id):
        return self._fake_guilds.get(guild_id)

    async def fetch_guild(self, guild_id):
        if guild_id not in self._fake_guilds:
            raise _not_found("Unknown Guild")
        return self._fake_guilds[guild_id]

    async def fetch_user(self, user_id):
        user = MagicMock(spec=discord.User)
        user.id = user_id
        user.send = AsyncMock()
        return user


# --------------------------------------------------------------------------------- fixtures

@pytest.fixture
def wired(db_conn, monkeypatch):
    """main and server both use the real test database, as in production (autocommit on)."""
    monkeypatch.setattr(main, "cnx", db_conn)
    monkeypatch.setattr(server, "cnx", db_conn)
    return db_conn
>>>>>>> 6856d03be7a08ade9c5786f43c86fa02265e4d15


@pytest.fixture
def portal(monkeypatch):
<<<<<<< HEAD
    stub = sp.StubPortal().start()
    monkeypatch.setenv("TOKEN_URL", stub.token_url)
    monkeypatch.setenv("USER_API_URL", stub.user_url)
    monkeypatch.setenv("AUTHORIZE_URL", stub.base + "/authorize")
    monkeypatch.setenv("CLIENT_ID", "test-client")
    monkeypatch.setenv("CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("REDIRECT_URI", "http://localhost/oauth/callback")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
=======
    stub = portal_stub.PortalStub().start()
    monkeypatch.setenv("TOKEN_URL", stub.base + "/token")
    monkeypatch.setenv("USER_API_URL", stub.base + "/userinfo")
    monkeypatch.setenv("AUTHORIZE_URL", stub.base + "/authorize")
    monkeypatch.setenv("CLIENT_ID", "synthetic-client")
    monkeypatch.setenv("CLIENT_SECRET", "synthetic-secret")
    monkeypatch.setenv("REDIRECT_URI", "http://localhost/oauth/callback")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
>>>>>>> 6856d03be7a08ade9c5786f43c86fa02265e4d15
    yield stub
    stub.stop()


@pytest.fixture
<<<<<<< HEAD
def web(db, monkeypatch):
    monkeypatch.setitem(server.app.config, "TESTING", True)
    monkeypatch.setitem(server.app.config, "PROPAGATE_EXCEPTIONS", True)
    return server.app.test_client()


# --- discord.py-level fakes ---------------------------------------------------------------------

def fake_role(role_id, name):
    r = MagicMock(spec=discord.Role)
    r.id, r.name = role_id, name
    return r


def fake_channel(channel_id):
    ch = MagicMock(spec=discord.TextChannel)
    ch.id = channel_id
    ch.send = AsyncMock()
    return ch


def fake_member(member_id, guild, roles=()):
    m = MagicMock(spec=discord.Member)
    m.id, m.name, m.display_name = member_id, f"user{member_id}", f"User {member_id}"
    m.mention = f"<@{member_id}>"
    m.roles = list(roles)
    m.guild = guild
    m.add_roles = AsyncMock()
    m.remove_roles = AsyncMock()
    m.send = AsyncMock(return_value=SimpleNamespace(id=9001))
    return m


def fake_guild(roles=(), channels=()):
    g = MagicMock(spec=discord.Guild)
    g.id, g.name = GUILD_ID, "Synthetic Guild"
    g.roles = list(roles)
    chans = {c.id: c for c in channels}
    g.fetch_channel = AsyncMock(side_effect=lambda cid: chans[cid])
    g.get_channel = MagicMock(side_effect=lambda cid: chans.get(cid))
    g.members_by_id = {}
    g.get_member = MagicMock(side_effect=lambda uid: g.members_by_id.get(uid))
    g.fetch_member = AsyncMock(side_effect=lambda uid: g.members_by_id[uid])

    async def _members(*a, **k):
        for m in list(g.members_by_id.values()):
            yield m
    g.fetch_members = _members
    return g


def add_member(guild, member):
    guild.members_by_id[member.id] = member
    member.guild = guild
    return member


@pytest.fixture
def client(db, monkeypatch):
    c = main.MyClient(intents=main.intents)
    c._connection.user = SimpleNamespace(id=999)
    return c


def attach(client, guild):
    client.fetch_guild = AsyncMock(return_value=guild)
    client.get_guild = MagicMock(return_value=guild)
    client.fetch_user = AsyncMock()
    return client


# --- flow 1: portal sign-in (FR-08, AC-06) ------------------------------------------------------

def test_flow1_authorize_redirects_to_the_portal_with_the_state(db, portal, web):
    resp = web.get(f"/oauth/authorize?state={STATE}")
    assert resp.status_code == 302
    assert resp.headers["Location"].startswith(portal.base + "/authorize?")
    assert f"state={STATE}" in resp.headers["Location"]


def test_flow1_valid_member_gets_an_authorization_row(db, portal, web):
    seed_state(db)
    resp = web.get(f"/oauth/callback?state={STATE}&code=abc")
    assert resp.status_code == 200
    got = rows(db, "SELECT discord_user_id, access_token, last_authorized FROM user_authorizations")
    assert [(r[0], r[1]) for r in got] == [(USER_ID, "US0000000001")]
    assert got[0][2] is not None
    # the callback leaves the state row for the bot's loop to find
    assert rows(db, "SELECT user_id FROM user_states WHERE state = %s", (STATE,)) == [(USER_ID,)]


def test_flow1_signing_in_twice_keeps_one_row(db, portal, web):
    seed_state(db)
    for _ in range(2):
        assert web.get(f"/oauth/callback?state={STATE}&code=abc").status_code == 200
    assert rows(db, "SELECT COUNT(*) FROM user_authorizations") == [(1,)]


def test_flow1_expired_member_gets_no_row_and_is_told_why(db, portal, web):
    seed_state(db)
    portal.user_reply = sp.Reply(200, sp.conforming_user_info(expiration="2001-01-01"))
    resp = web.get(f"/oauth/callback?state={STATE}&code=abc")
    assert resp.status_code == 400
    assert b"expired" in resp.data.lower()
    assert rows(db, "SELECT * FROM user_authorizations") == []


@pytest.mark.parametrize("mtype", ["None", "DNR", "Expelled", "Resigned"])
def test_flow1_invalid_membership_type_gets_no_row_and_is_told_why(db, portal, web, mtype):
    seed_state(db)
    portal.user_reply = sp.Reply(200, sp.conforming_user_info(membership_type=mtype))
    resp = web.get(f"/oauth/callback?state={STATE}&code=abc")
    assert resp.status_code == 400
    assert b"Invalid membership" in resp.data
    assert rows(db, "SELECT * FROM user_authorizations") == []


def test_flow1_unknown_state_gets_no_row(db, portal, web, monkeypatch):
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    resp = web.get("/oauth/callback?state=never-issued&code=abc")
    assert resp.status_code == 400
    assert rows(db, "SELECT * FROM user_authorizations") == []


def test_flow1_state_older_than_15_minutes_gets_no_row(db, portal, web, monkeypatch):
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    run(db, "INSERT INTO user_states (state, user_id, guild_id, timestamp) VALUES (%s, %s, %s, %s)",
        (STATE, USER_ID, GUILD_ID, utc_naive_now() - datetime.timedelta(minutes=30)))
    resp = web.get(f"/oauth/callback?state={STATE}&code=abc")
    assert resp.status_code == 400
    assert rows(db, "SELECT * FROM user_authorizations") == []


# --- flow 2: check_user_states grants the verified role (FR-09, AC-07) --------------------------

async def test_flow2_signed_in_member_is_granted_the_verified_role(db, portal, web, client):
    seed_state(db)
    seed_portal_user(db)
    seed_server_role(db)
    assert web.get(f"/oauth/callback?state={STATE}&code=abc").status_code == 200

    role = fake_role(ROLE_ID, "Verified")
    guild = fake_guild([role], [fake_channel(LOG_CH)])
    member = add_member(guild, fake_member(USER_ID, guild))
    attach(client, guild)

    await client._check_user_states_once()

    member.add_roles.assert_awaited_once_with(role)
    assert rows(db, "SELECT * FROM user_states WHERE user_id = %s", (USER_ID,)) == []  # consumed


async def test_flow2_member_without_authorization_is_not_granted_the_role(db, client):
    seed_state(db)
    seed_server_role(db)
    role = fake_role(ROLE_ID, "Verified")
    guild = fake_guild([role])
    member = add_member(guild, fake_member(USER_ID, guild))
    attach(client, guild)
    await client._check_user_states_once()
    member.add_roles.assert_not_awaited()


async def test_flow2_welcome_goes_to_the_verification_channel_when_set(db, client):
    seed_state(db)
    seed_authorization(db)
    seed_portal_user(db)
    seed_server_role(db)
    run(db, "INSERT INTO server_verification (guild_id, channel_id) VALUES (%s, %s)", (GUILD_ID, VER_CH))
    ver = fake_channel(VER_CH)
    role = fake_role(ROLE_ID, "Verified")
    guild = fake_guild([role], [ver])
    add_member(guild, fake_member(USER_ID, guild))
    attach(client, guild)
    await client._check_user_states_once()
    ver.send.assert_awaited_once()
    assert "membership verified" in ver.send.await_args.args[0]


# --- flow 3: daily expiry (FR-10, AC-08) --------------------------------------------------------

def _expired_setup(db, client):
    seed_authorization(db)
    seed_portal_user(db, expiration=datetime.date.today() - datetime.timedelta(days=10))
    seed_server_role(db)
    role = fake_role(ROLE_ID, "Verified")
    guild = fake_guild([role], [fake_channel(LOG_CH)])
    member = add_member(guild, fake_member(USER_ID, guild, roles=[role]))
    attach(client, guild)
    return role, guild, member


async def test_flow3_expired_member_is_recorded_and_loses_authorization(db, client):
    _expired_setup(db, client)
    await client._daily_task_once()
    got = rows(db, "SELECT discord_user_id, membership_number FROM expired_members")
    assert got == [(USER_ID, MEMBER_NO)]
    assert rows(db, "SELECT * FROM user_authorizations") == []


async def test_flow3_daily_pass_removes_the_verified_role_from_an_expired_member(db, client):
    """AC-08 as written: one daily pass removes the role and records the member."""
    role, guild, member = _expired_setup(db, client)
    await client._daily_task_once()
    member.remove_roles.assert_awaited_once_with(role)
    assert rows(db, "SELECT discord_user_id FROM expired_members") == [(USER_ID,)]


async def test_flow3_role_is_removed_once_the_member_is_past_the_grace_period(db, client):
    """Documents the mechanism: flagged on the first pass, removed on a pass after the grace."""
    role, guild, member = _expired_setup(db, client)
    await client._daily_task_once()
    run(db, "UPDATE unauthorized_users SET notified_at = %s", (datetime.datetime.now() - datetime.timedelta(days=3),))
    run(db, "DELETE FROM daily_tasks")
    await client._daily_task_once()
    member.remove_roles.assert_awaited_once_with(role)
    assert rows(db, "SELECT * FROM unauthorized_users") == []


async def test_flow3_member_with_a_current_membership_keeps_the_role(db, client):
    seed_authorization(db)
    seed_portal_user(db)
    seed_server_role(db)
    role = fake_role(ROLE_ID, "Verified")
    guild = fake_guild([role])
    member = add_member(guild, fake_member(USER_ID, guild, roles=[role]))
    attach(client, guild)
    await client._daily_task_once()
    member.remove_roles.assert_not_awaited()
    assert rows(db, "SELECT * FROM expired_members") == []


async def test_flow3_daily_pass_runs_once_a_day(db, client):
    role, guild, member = _expired_setup(db, client)
    await client._daily_task_once()
    first = len(guild.fetch_channel.await_args_list)
    run(db, "DELETE FROM expired_members")
    await client._daily_task_once()
    assert rows(db, "SELECT * FROM expired_members") == []  # gated: section A did not run again
    assert len(guild.fetch_channel.await_args_list) == first


# --- flow 4: event role assignment (FR-11, AC-09) -----------------------------------------------

def _event_setup(db, attendee=True, expiration=None):
    seed_authorization(db)
    seed_portal_user(db, expiration=expiration)
    run(db, "INSERT INTO `mes-portal`.PortalEvent (id, name, zeffyTicketingId) VALUES (%s, 'Synthetic Event', 'zt1')", (EVENT_ID,))
    if attendee:
        run(db, "INSERT INTO `mes-portal`.EventAttendee (id, event_id, user_id, membershipNumberSubmitted) "
                "VALUES (1, %s, %s, NULL)", (EVENT_ID, PORTAL_USER_ID))
    run(db, "INSERT INTO server_event_roles (guild_id, event_id, role_id) VALUES (%s, %s, %s)",
        (GUILD_ID, EVENT_ID, EVENT_ROLE_ID))
    ev_role = fake_role(EVENT_ROLE_ID, "Event Attendee")
    guild = fake_guild([ev_role], [fake_channel(LOG_CH)])
    member = add_member(guild, fake_member(USER_ID, guild))
    return ev_role, guild, member


async def test_flow4_attendee_is_granted_the_event_role_on_join(db, client):
    ev_role, guild, member = _event_setup(db)
    attach(client, guild)
    await client.assign_event_role(member)
    member.add_roles.assert_awaited_once_with(ev_role)


async def test_flow4_attendee_is_granted_the_event_role_by_the_periodic_scan(db, client):
    ev_role, guild, member = _event_setup(db)
    attach(client, guild)
    await client._check_user_states_once()
    member.add_roles.assert_awaited_once_with(ev_role)


async def test_flow4_attendee_matched_by_submitted_membership_number(db, client):
    ev_role, guild, member = _event_setup(db, attendee=False)
    run(db, "INSERT INTO `mes-portal`.EventAttendee (id, event_id, user_id, membershipNumberSubmitted) "
            "VALUES (2, %s, NULL, %s)", (EVENT_ID, MEMBER_NO))
    attach(client, guild)
    await client.assign_event_role(member)
    member.add_roles.assert_awaited_once_with(ev_role)


async def test_flow4_member_not_registered_for_the_event_gets_no_role(db, client):
    ev_role, guild, member = _event_setup(db, attendee=False)
    attach(client, guild)
    await client.assign_event_role(member)
    member.add_roles.assert_not_awaited()


async def test_flow4_attendee_registered_for_another_event_gets_no_role(db, client):
    ev_role, guild, member = _event_setup(db, attendee=False)
    run(db, "INSERT INTO `mes-portal`.EventAttendee (id, event_id, user_id) VALUES (3, 99, %s)", (PORTAL_USER_ID,))
    attach(client, guild)
    await client.assign_event_role(member)
    member.add_roles.assert_not_awaited()


async def test_flow4_attendee_without_verification_gets_no_role(db, client):
    ev_role, guild, member = _event_setup(db)
    run(db, "DELETE FROM user_authorizations")
    attach(client, guild)
    await client.assign_event_role(member)
    member.add_roles.assert_not_awaited()


async def test_flow4_attendee_with_an_expired_membership_gets_no_role(db, client):
    ev_role, guild, member = _event_setup(db, expiration=datetime.date.today() - datetime.timedelta(days=5))
    attach(client, guild)
    await client.assign_event_role(member)
    member.add_roles.assert_not_awaited()


# --- flow 5: leaving and rejoining a guild (FR-12, AC-10) ---------------------------------------

async def test_flow5_leaving_deactivates_and_rejoining_reactivates(db, client):
    seed_server_role(db)
    guild = fake_guild()
    assert rows(db, "SELECT active FROM server_roles WHERE guild_id = %s", (GUILD_ID,)) == [(1,)]
    await client.on_guild_remove(guild)
    assert rows(db, "SELECT active, role_id FROM server_roles WHERE guild_id = %s", (GUILD_ID,)) == [(0, ROLE_ID)]
    await client.on_guild_join(guild)
    assert rows(db, "SELECT active, role_id FROM server_roles WHERE guild_id = %s", (GUILD_ID,)) == [(1, ROLE_ID)]


async def test_flow5_leaving_a_guild_with_no_row_changes_nothing(db, client):
    await client.on_guild_remove(fake_guild())
    assert rows(db, "SELECT * FROM server_roles") == []


async def test_flow5_leaving_keeps_the_rest_of_the_guilds_configuration(db, client):
    seed_server_role(db)
    run(db, "INSERT INTO server_logging (guild_id, channel_id) VALUES (%s, %s)", (GUILD_ID, LOG_CH))
    await client.on_guild_remove(fake_guild())
    assert rows(db, "SELECT channel_id FROM server_logging") == [(LOG_CH,)]


# --- flow 6: admin commands (FR-13, AC-11) ------------------------------------------------------

def fake_message(content, guild, channel, admin=True, mentions=()):
    author = MagicMock(spec=discord.Member)
    author.id = 7001
    author.guild_permissions = SimpleNamespace(administrator=admin)
    msg = MagicMock(spec=discord.Message)
    msg.content = content
    msg.author = author
    msg.guild = guild
    msg.channel = channel
    msg.channel_mentions = list(mentions)
    msg.reply = AsyncMock()
    return msg


@pytest.fixture
def admin_env(db, client):
    role = fake_role(ROLE_ID, "Verified")
    ev_role = fake_role(EVENT_ROLE_ID, "Event Attendee")
    here = fake_channel(LOG_CH)
    other = fake_channel(VER_CH)
    guild = fake_guild([role, ev_role], [here, other])
    attach(client, guild)
    return SimpleNamespace(client=client, guild=guild, here=here, other=other, role=role, ev_role=ev_role)


async def send(env, content, admin=True, mentions=()):
    msg = fake_message(content, env.guild, env.here, admin, mentions)
    await env.client.on_message(msg)
    return msg


async def test_flow6_role_by_name_and_by_id(db, admin_env):
    await send(admin_env, "!role Verified")
    assert rows(db, "SELECT guild_id, role_id, active FROM server_roles") == [(GUILD_ID, ROLE_ID, 1)]
    await send(admin_env, f"!role {EVENT_ROLE_ID}")
    assert rows(db, "SELECT role_id FROM server_roles") == [(EVENT_ROLE_ID,)]


async def test_flow6_role_unknown_name_stores_nothing(db, admin_env):
    msg = await send(admin_env, "!role No Such Role")
    assert rows(db, "SELECT * FROM server_roles") == []
    msg.reply.assert_awaited()


async def test_flow6_setlog_with_a_channel_mention(db, admin_env):
    await send(admin_env, "!setlog #verification", mentions=[admin_env.other])
    assert rows(db, "SELECT guild_id, channel_id FROM server_logging") == [(GUILD_ID, VER_CH)]


async def test_flow6_setlog_without_argument_uses_the_current_channel(db, admin_env):
    await send(admin_env, "!setlog")
    assert rows(db, "SELECT guild_id, channel_id FROM server_logging") == [(GUILD_ID, LOG_CH)]


async def test_flow6_setver_with_a_channel_mention(db, admin_env):
    await send(admin_env, "!setver #verification", mentions=[admin_env.other])
    assert rows(db, "SELECT guild_id, channel_id FROM server_verification") == [(GUILD_ID, VER_CH)]


async def test_flow6_setevent_then_clearevent(db, admin_env):
    await send(admin_env, f"!setevent {EVENT_ID} Event Attendee")
    assert rows(db, "SELECT guild_id, event_id, role_id FROM server_event_roles") == [(GUILD_ID, EVENT_ID, EVENT_ROLE_ID)]
    await send(admin_env, f"!setevent {EVENT_ID + 1} {EVENT_ROLE_ID}")
    assert rows(db, "SELECT event_id FROM server_event_roles") == [(EVENT_ID + 1,)]
    await send(admin_env, "!clearevent")
    assert rows(db, "SELECT * FROM server_event_roles WHERE guild_id = %s", (GUILD_ID,)) == []


async def test_flow6_setevent_with_a_non_numeric_event_stores_nothing(db, admin_env):
    await send(admin_env, "!setevent abc Event Attendee")
    assert rows(db, "SELECT * FROM server_event_roles") == []


@pytest.mark.parametrize("content", ["!role Verified", "!setlog", "!setver #v", "!setevent 5 Event Attendee", "!clearevent"])
async def test_flow6_non_admins_change_nothing(db, admin_env, content):
    run(db, "INSERT INTO server_event_roles (guild_id, event_id, role_id) VALUES (%s, %s, %s)",
        (GUILD_ID, EVENT_ID, EVENT_ROLE_ID))
    msg = await send(admin_env, content, admin=False, mentions=[admin_env.other])
    msg.reply.assert_awaited()
    for table in ("server_roles", "server_logging", "server_verification"):
        assert rows(db, f"SELECT * FROM {table}") == []
    assert rows(db, "SELECT event_id FROM server_event_roles") == [(EVENT_ID,)]


async def test_flow6_commands_in_a_dm_change_nothing(db, admin_env):
    msg = fake_message("!setlog", None, MagicMock(spec=discord.DMChannel))
    await admin_env.client.on_message(msg)
    assert rows(db, "SELECT * FROM server_logging") == []
=======
def web(wired):
    server.app.config["TESTING"] = True
    server.app.config["PROPAGATE_EXCEPTIONS"] = True
    return server.app.test_client()


@pytest.fixture
def world(wired):
    """One guild with a verified role and an event role, one ordinary member, a fake client."""
    verified = make_role(ROLE_ID, "Verified")
    event_role = make_role(EVENT_ROLE_ID, "Event Role")
    log_channel = make_channel(LOG_CHANNEL_ID)
    ver_channel = make_channel(VER_CHANNEL_ID)
    guild = make_guild(GUILD_ID, [verified, event_role], channels=[log_channel, ver_channel])
    member = guild.add_member(make_member(USER_ID, guild))
    client = FakeClient([guild])
    return SimpleNamespace(guild=guild, member=member, client=client, verified=verified,
                           event_role=event_role, log_channel=log_channel, ver_channel=ver_channel)


def rows(conn, sql, params=()):
    cur = conn.cursor()
    cur.execute(sql, params)
    result = cur.fetchall()
    cur.close()
    return result


def run(conn, sql, params=()):
    cur = conn.cursor()
    cur.execute(sql, params)
    cur.close()


def add_portal_member(conn, number=MEMBERSHIP_NUMBER, expires=None, first="Sam", last="Synthetic", nickname=None):
    expires = expires or (date.today() + timedelta(days=200)).isoformat()
    run(conn, "INSERT INTO `mes-portal`.User (firstName, lastName, nickname, membershipNumber, "
              "membershipExpiration, membershipType) VALUES (%s, %s, %s, %s, %s, 'Full')",
        (first, last, nickname, number, expires))
    return rows(conn, "SELECT id FROM `mes-portal`.User WHERE membershipNumber = %s", (number,))[0][0]


def authorize(conn, discord_id=USER_ID, number=MEMBERSHIP_NUMBER):
    run(conn, "INSERT INTO user_authorizations (discord_user_id, access_token) VALUES (%s, %s)", (discord_id, number))


async def start_sign_in(world, conn):
    """Run the bot's join handler for an unverified member and return the state it issued."""
    await world.client.on_member_join(world.member)
    states = rows(conn, "SELECT state, user_id, guild_id FROM user_states")
    assert len(states) == 1, "on_member_join should write exactly one user_states row"
    state, user_id, guild_id = states[0]
    assert (user_id, guild_id) == (USER_ID, GUILD_ID)
    link = world.member.send.await_args.args[0]
    assert f"/oauth/authorize?state={state}" in link
    assert len(rows(conn, "SELECT message_id FROM auth_messages WHERE state = %s", (state,))) == 1
    return state


def redirect_and_callback(web, portal, state, **user_info):
    resp = web.get("/oauth/authorize", query_string={"state": state})
    assert resp.status_code == 302 and f"state={state}" in resp.headers["Location"]
    portal.set_userinfo(portal_stub.valid_user_info(**user_info))
    return web.get("/oauth/callback", query_string={"state": state, "code": "synthetic-code"})


# ============================================================= flow 1: portal sign-in (AC-06)

async def test_flow1_valid_member_gets_an_authorization_row(wired, web, portal, world):
    state = await start_sign_in(world, wired)

    resp = redirect_and_callback(web, portal, state, membershipNumber=MEMBERSHIP_NUMBER)

    assert resp.status_code == 200 and resp.get_data(as_text=True) == "Success"
    auth = rows(wired, "SELECT discord_user_id, access_token, last_authorized FROM user_authorizations")
    assert [(a[0], a[1]) for a in auth] == [(USER_ID, MEMBERSHIP_NUMBER)]
    assert auth[0][2] is not None
    # the callback must leave user_states for the bot's loop (see server.oauth_callback)
    assert len(rows(wired, "SELECT state FROM user_states WHERE state = %s", (state,))) == 1


@pytest.mark.parametrize("membership_type", ["Full", "Trial", "Monthly"])
async def test_flow1_every_paying_type_is_authorized(wired, web, portal, world, membership_type):
    state = await start_sign_in(world, wired)
    resp = redirect_and_callback(web, portal, state, membershipType=membership_type)
    assert resp.status_code == 200
    assert len(rows(wired, "SELECT 1 FROM user_authorizations")) == 1


async def test_flow1_expired_member_gets_no_row_and_is_told_why(wired, web, portal, world):
    state = await start_sign_in(world, wired)
    expired = (date.today() - timedelta(days=10)).isoformat()

    resp = redirect_and_callback(web, portal, state, membershipExpiration=expired)

    assert resp.status_code == 400
    assert "expired" in resp.get_data(as_text=True).lower()
    assert rows(wired, "SELECT 1 FROM user_authorizations") == []


@pytest.mark.parametrize("membership_type", ["None", "DNR", "Expelled", "Resigned"])
async def test_flow1_invalid_membership_type_gets_no_row_and_is_told_why(wired, web, portal, world, membership_type):
    state = await start_sign_in(world, wired)

    resp = redirect_and_callback(web, portal, state, membershipType=membership_type)

    assert resp.status_code == 400
    assert "invalid membership" in resp.get_data(as_text=True).lower()
    assert rows(wired, "SELECT 1 FROM user_authorizations") == []


async def test_flow1_unknown_state_gets_no_row(wired, web, portal, world, monkeypatch):
    monkeypatch.setattr(server.time, "sleep", lambda *_: None)
    resp = web.get("/oauth/callback", query_string={"state": "never-issued", "code": "synthetic-code"})
    assert resp.status_code == 400
    assert rows(wired, "SELECT 1 FROM user_authorizations") == []


async def test_flow1_a_state_older_than_15_minutes_is_refused(wired, web, portal, world, monkeypatch):
    monkeypatch.setattr(server.time, "sleep", lambda *_: None)
    run(wired, "INSERT INTO user_states (state, user_id, guild_id, timestamp) "
               "VALUES ('old-state', %s, %s, NOW() - INTERVAL 2 HOUR)", (USER_ID, GUILD_ID))
    resp = web.get("/oauth/callback", query_string={"state": "old-state", "code": "synthetic-code"})
    assert resp.status_code == 400
    assert rows(wired, "SELECT 1 FROM user_authorizations") == []


# ======================================================= flow 2: role is granted (AC-07)

async def test_flow2_check_user_states_grants_the_verified_role_after_sign_in(wired, web, portal, world):
    run(wired, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE)", (GUILD_ID, ROLE_ID))
    add_portal_member(wired)
    state = await start_sign_in(world, wired)
    resp = redirect_and_callback(web, portal, state)
    assert resp.status_code == 200
    world.member.add_roles.reset_mock()

    await world.client._check_user_states_once()

    world.member.add_roles.assert_awaited_once_with(world.verified)
    assert world.verified in world.member.roles
    # the loop cleans the state up after granting
    assert rows(wired, "SELECT 1 FROM user_states WHERE user_id = %s", (USER_ID,)) == []


async def test_flow2_welcome_goes_to_the_verification_channel_when_one_is_set(wired, web, portal, world):
    run(wired, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE)", (GUILD_ID, ROLE_ID))
    run(wired, "INSERT INTO server_verification (guild_id, channel_id) VALUES (%s, %s)", (GUILD_ID, VER_CHANNEL_ID))
    add_portal_member(wired)
    state = await start_sign_in(world, wired)
    redirect_and_callback(web, portal, state)

    await world.client._check_user_states_once()

    world.ver_channel.send.assert_awaited()
    assert "membership verified" in world.ver_channel.send.await_args.args[0]


async def test_flow2_no_authorization_means_no_role(wired, world):
    run(wired, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE)", (GUILD_ID, ROLE_ID))
    state = await start_sign_in(world, wired)
    world.member.add_roles.reset_mock()

    await world.client._check_user_states_once()

    world.member.add_roles.assert_not_awaited()
    assert len(rows(wired, "SELECT state FROM user_states WHERE state = %s", (state,))) == 1


# ===================================================== flow 3: daily expiry pass (AC-08)

async def test_flow3_daily_pass_removes_the_role_and_records_the_expired_member(wired, world):
    expired_on = (date.today() - timedelta(days=10)).isoformat()
    run(wired, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE)", (GUILD_ID, ROLE_ID))
    add_portal_member(wired, expires=expired_on)
    authorize(wired)
    # the member was flagged by an earlier daily pass, past the grace period
    run(wired, "INSERT INTO unauthorized_users (user_id, guild_id, notified_at) "
               "VALUES (%s, %s, NOW() - INTERVAL 3 DAY)", (USER_ID, GUILD_ID))
    world.member.roles.append(world.verified)

    await world.client._daily_task_once()

    world.member.remove_roles.assert_awaited_once_with(world.verified)
    assert world.verified not in world.member.roles
    expired = rows(wired, "SELECT discord_user_id, membership_number, membership_expiration FROM expired_members")
    assert [(e[0], e[1], str(e[2])) for e in expired] == [(USER_ID, MEMBERSHIP_NUMBER, expired_on)]
    assert rows(wired, "SELECT 1 FROM user_authorizations") == []
    assert rows(wired, "SELECT 1 FROM unauthorized_users WHERE user_id = %s", (USER_ID,)) == []


async def test_flow3_a_current_member_keeps_the_role_and_is_not_recorded(wired, world):
    run(wired, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE)", (GUILD_ID, ROLE_ID))
    add_portal_member(wired)
    authorize(wired)
    world.member.roles.append(world.verified)

    await world.client._daily_task_once()

    world.member.remove_roles.assert_not_awaited()
    assert world.verified in world.member.roles
    assert rows(wired, "SELECT 1 FROM expired_members") == []
    assert len(rows(wired, "SELECT 1 FROM user_authorizations")) == 1


async def test_flow3_a_verified_member_missing_the_role_is_healed(wired, world):
    run(wired, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE)", (GUILD_ID, ROLE_ID))
    add_portal_member(wired)
    authorize(wired)

    await world.client._daily_task_once()

    world.member.add_roles.assert_awaited_once_with(world.verified)


async def test_flow3_the_daily_pass_runs_only_once_a_day(wired, world):
    run(wired, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE)", (GUILD_ID, ROLE_ID))
    add_portal_member(wired)
    authorize(wired)

    await world.client._daily_task_once()
    world.member.add_roles.reset_mock()
    world.member.roles.clear()
    await world.client._daily_task_once()

    world.member.add_roles.assert_not_awaited()
    assert {r[0] for r in rows(wired, "SELECT task_name FROM daily_tasks")} == {
        "expiration_notifications", "daily_maintenance"}


# ============================================================= flow 4: event roles (AC-09)

def configure_event(conn, expires=None, attend=True, number=MEMBERSHIP_NUMBER):
    run(conn, "INSERT INTO server_event_roles (guild_id, event_id, role_id) VALUES (%s, %s, %s)",
        (GUILD_ID, EVENT_ID, EVENT_ROLE_ID))
    run(conn, "INSERT INTO `mes-portal`.PortalEvent (id, name) VALUES (%s, 'Synthetic Event')", (EVENT_ID,))
    portal_user_id = add_portal_member(conn, number=number, expires=expires)
    if attend:
        run(conn, "INSERT INTO `mes-portal`.EventAttendee (event_id, user_id, membershipNumberSubmitted) "
                  "VALUES (%s, %s, %s)", (EVENT_ID, portal_user_id, number))
    authorize(conn, number=number)


async def test_flow4_assign_event_role_grants_it_to_a_registered_verified_member(wired, world):
    configure_event(wired)

    await world.client.assign_event_role(world.member)

    world.member.add_roles.assert_awaited_once_with(world.event_role)


async def test_flow4_the_periodic_scan_grants_it_too(wired, world):
    configure_event(wired)

    await world.client._check_user_states_once()

    world.member.add_roles.assert_awaited_once_with(world.event_role)
    assert world.event_role in world.member.roles


async def test_flow4_a_member_not_registered_for_the_event_gets_nothing(wired, world):
    configure_event(wired, attend=False)

    await world.client.assign_event_role(world.member)
    await world.client._check_user_states_once()

    world.member.add_roles.assert_not_awaited()


async def test_flow4_a_registered_member_with_an_expired_membership_gets_nothing(wired, world):
    configure_event(wired, expires=(date.today() - timedelta(days=5)).isoformat())

    await world.client.assign_event_role(world.member)

    world.member.add_roles.assert_not_awaited()


async def test_flow4_attendee_matched_by_the_submitted_membership_number(wired, world):
    run(wired, "INSERT INTO server_event_roles (guild_id, event_id, role_id) VALUES (%s, %s, %s)",
        (GUILD_ID, EVENT_ID, EVENT_ROLE_ID))
    add_portal_member(wired)
    run(wired, "INSERT INTO `mes-portal`.EventAttendee (event_id, user_id, membershipNumberSubmitted) "
               "VALUES (%s, NULL, %s)", (EVENT_ID, MEMBERSHIP_NUMBER))
    authorize(wired)

    await world.client.assign_event_role(world.member)

    world.member.add_roles.assert_awaited_once_with(world.event_role)


# ======================================================== flow 5: leaving and rejoining (AC-10)

async def test_flow5_leaving_deactivates_the_guild_and_rejoining_reactivates_it(wired, world):
    run(wired, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE)", (GUILD_ID, ROLE_ID))

    await world.client.on_guild_remove(world.guild)
    assert rows(wired, "SELECT active FROM server_roles WHERE guild_id = %s", (GUILD_ID,)) == [(0,)]

    await world.client.on_guild_join(world.guild)
    assert rows(wired, "SELECT guild_id, role_id, active FROM server_roles") == [(GUILD_ID, ROLE_ID, 1)]


async def test_flow5_leaving_keeps_the_guild_configuration(wired, world):
    run(wired, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE)", (GUILD_ID, ROLE_ID))
    run(wired, "INSERT INTO server_logging (guild_id, channel_id) VALUES (%s, %s)", (GUILD_ID, LOG_CHANNEL_ID))
    run(wired, "INSERT INTO server_event_roles (guild_id, event_id, role_id) VALUES (%s, %s, %s)",
        (GUILD_ID, EVENT_ID, EVENT_ROLE_ID))

    await world.client.on_guild_remove(world.guild)

    assert rows(wired, "SELECT role_id FROM server_roles WHERE guild_id = %s", (GUILD_ID,)) == [(ROLE_ID,)]
    assert len(rows(wired, "SELECT 1 FROM server_logging")) == 1
    assert len(rows(wired, "SELECT 1 FROM server_event_roles")) == 1


async def test_flow5_only_the_departed_guild_is_deactivated(wired, world):
    run(wired, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE), (%s, %s, TRUE)",
        (GUILD_ID, ROLE_ID, OTHER_GUILD_ID, ROLE_ID))

    await world.client.on_guild_remove(world.guild)

    assert rows(wired, "SELECT guild_id, active FROM server_roles ORDER BY guild_id") == [
        (GUILD_ID, 0), (OTHER_GUILD_ID, 1)]


async def test_flow5_the_daily_run_deactivates_a_guild_discord_no_longer_has(wired, world):
    run(wired, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, %s, TRUE)", (OTHER_GUILD_ID, ROLE_ID))

    await world.client._daily_task_once()

    assert rows(wired, "SELECT active FROM server_roles WHERE guild_id = %s", (OTHER_GUILD_ID,)) == [(0,)]


# ======================================================== flow 6: admin commands (AC-11)

def make_message(world, content, admin=True, mentions=(), channel_id=777):
    author = make_member(USER_ID + 1, world.guild, name="Admin")
    author.guild_permissions = MagicMock(spec=discord.Permissions)
    author.guild_permissions.administrator = admin
    channel = make_channel(channel_id)
    message = MagicMock(spec=discord.Message, name="message")
    message.content = content
    message.author = author
    message.guild = world.guild
    message.channel = channel
    message.channel_mentions = list(mentions)
    message.reply = AsyncMock(name="reply")
    return message


async def test_flow6_setlog_stores_the_mentioned_channel(wired, world):
    msg = make_message(world, f"!setlog <#{LOG_CHANNEL_ID}>", mentions=[world.log_channel])
    await world.client.on_message(msg)
    assert rows(wired, "SELECT guild_id, channel_id FROM server_logging") == [(GUILD_ID, LOG_CHANNEL_ID)]


async def test_flow6_setlog_without_a_mention_uses_the_current_channel(wired, world):
    msg = make_message(world, "!setlog", channel_id=777)
    await world.client.on_message(msg)
    assert rows(wired, "SELECT guild_id, channel_id FROM server_logging") == [(GUILD_ID, 777)]


async def test_flow6_setver_stores_the_verification_channel(wired, world):
    msg = make_message(world, f"!setver <#{VER_CHANNEL_ID}>", mentions=[world.ver_channel])
    await world.client.on_message(msg)
    assert rows(wired, "SELECT guild_id, channel_id FROM server_verification") == [(GUILD_ID, VER_CHANNEL_ID)]


@pytest.mark.parametrize("argument", ["Verified", str(ROLE_ID)])
async def test_flow6_role_stores_the_role_by_name_or_id(wired, world, argument):
    msg = make_message(world, f"!role {argument}")
    await world.client.on_message(msg)
    assert rows(wired, "SELECT guild_id, role_id, active FROM server_roles") == [(GUILD_ID, ROLE_ID, 1)]


async def test_flow6_role_reactivates_an_inactive_guild(wired, world):
    run(wired, "INSERT INTO server_roles (guild_id, role_id, active) VALUES (%s, 1, FALSE)", (GUILD_ID,))
    await world.client.on_message(make_message(world, "!role Verified"))
    assert rows(wired, "SELECT role_id, active FROM server_roles") == [(ROLE_ID, 1)]


async def test_flow6_setevent_stores_and_clearevent_removes_the_event_role(wired, world):
    await world.client.on_message(make_message(world, f"!setevent {EVENT_ID} Event Role"))
    assert rows(wired, "SELECT guild_id, event_id, role_id FROM server_event_roles") == [
        (GUILD_ID, EVENT_ID, EVENT_ROLE_ID)]

    await world.client.on_message(make_message(world, "!setevent 56 %d" % EVENT_ROLE_ID))
    assert rows(wired, "SELECT event_id, role_id FROM server_event_roles") == [(56, EVENT_ROLE_ID)]

    await world.client.on_message(make_message(world, "!clearevent"))
    assert rows(wired, "SELECT 1 FROM server_event_roles WHERE guild_id = %s", (GUILD_ID,)) == []


async def test_flow6_all_admin_commands_in_sequence(wired, world):
    commands = [
        (f"!setlog <#{LOG_CHANNEL_ID}>", [world.log_channel]),
        (f"!setver <#{VER_CHANNEL_ID}>", [world.ver_channel]),
        ("!role Verified", []),
        (f"!setevent {EVENT_ID} Event Role", []),
    ]
    for content, mentions in commands:
        await world.client.on_message(make_message(world, content, mentions=mentions))
    assert rows(wired, "SELECT channel_id FROM server_logging WHERE guild_id = %s", (GUILD_ID,)) == [(LOG_CHANNEL_ID,)]
    assert rows(wired, "SELECT channel_id FROM server_verification WHERE guild_id = %s", (GUILD_ID,)) == [(VER_CHANNEL_ID,)]
    assert rows(wired, "SELECT role_id FROM server_roles WHERE guild_id = %s", (GUILD_ID,)) == [(ROLE_ID,)]
    assert rows(wired, "SELECT event_id, role_id FROM server_event_roles WHERE guild_id = %s", (GUILD_ID,)) == [
        (EVENT_ID, EVENT_ROLE_ID)]
    await world.client.on_message(make_message(world, "!clearevent"))
    assert rows(wired, "SELECT 1 FROM server_event_roles WHERE guild_id = %s", (GUILD_ID,)) == []
    assert len(rows(wired, "SELECT 1 FROM server_roles")) == 1  # the other settings stay


@pytest.mark.parametrize("content", ["!setlog", "!setver <#556>", "!role Verified", "!setevent 55 Event Role", "!clearevent"])
async def test_flow6_a_non_admin_cannot_change_settings(wired, world, content):
    msg = make_message(world, content, admin=False, mentions=[world.ver_channel])
    await world.client.on_message(msg)
    for table in ("server_logging", "server_verification", "server_roles", "server_event_roles"):
        assert rows(wired, f"SELECT 1 FROM {table}") == [], table
    msg.reply.assert_awaited()
>>>>>>> 6856d03be7a08ade9c5786f43c86fa02265e4d15
