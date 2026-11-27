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


@pytest.fixture
def portal(monkeypatch):
    stub = sp.StubPortal().start()
    monkeypatch.setenv("TOKEN_URL", stub.token_url)
    monkeypatch.setenv("USER_API_URL", stub.user_url)
    monkeypatch.setenv("AUTHORIZE_URL", stub.base + "/authorize")
    monkeypatch.setenv("CLIENT_ID", "test-client")
    monkeypatch.setenv("CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("REDIRECT_URI", "http://localhost/oauth/callback")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield stub
    stub.stop()


@pytest.fixture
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
