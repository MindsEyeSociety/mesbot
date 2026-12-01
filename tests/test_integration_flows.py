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


@pytest.fixture
def portal(monkeypatch):
    stub = portal_stub.PortalStub().start()
    monkeypatch.setenv("TOKEN_URL", stub.base + "/token")
    monkeypatch.setenv("USER_API_URL", stub.base + "/userinfo")
    monkeypatch.setenv("AUTHORIZE_URL", stub.base + "/authorize")
    monkeypatch.setenv("CLIENT_ID", "synthetic-client")
    monkeypatch.setenv("CLIENT_SECRET", "synthetic-secret")
    monkeypatch.setenv("REDIRECT_URI", "http://localhost/oauth/callback")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    yield stub
    stub.stop()


@pytest.fixture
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
