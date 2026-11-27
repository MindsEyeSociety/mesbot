"""Weekly fuzz targets for the handlers of outside input (FR-16 to FR-18, A-001).

Three targets, fuzzed with Hypothesis (already used for the property tests, so no new tool):
  (a) the ``state``, ``code`` and ``error`` query parameters of ``/oauth/callback`` and ``/oauth/authorize``;
  (b) the portal token and user-info JSON handled by ``oauth_callback``, including the date parse;
  (c) the command text parsed by ``on_message``.

A target passes when no input raises an unhandled exception. The fuzz job runs them with
``MESBOT_FUZZ=1`` and ``MESBOT_FUZZ_SECONDS`` (default 600) per target. The failing input is
written as JSON into ``MESBOT_FUZZ_ARTIFACT_DIR`` (default ``fuzz-artifacts``) so the job can upload
it. Inputs are synthetic (SEC-07), and no network, secret or real database is used. Without
``MESBOT_FUZZ=1`` only the quick harness self-tests run.
"""
import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote_from_bytes

import pytest
from hypothesis import given, settings, strategies as st, HealthCheck

import discord
import main
import server

pytestmark = pytest.mark.fuzz

FUZZ_ON = os.environ.get("MESBOT_FUZZ") == "1"
SECONDS = float(os.environ.get("MESBOT_FUZZ_SECONDS", "600"))
ARTIFACT_DIR = Path(os.environ.get("MESBOT_FUZZ_ARTIFACT_DIR", "fuzz-artifacts"))
ROUND_EXAMPLES = 500


class CrashInput(Exception):
    pass


def fuzz_for(name, seconds, strategy, body, artifact_dir):
    """Run ``body(example)`` on generated examples for ``seconds``; save the crashing example."""
    state = {"current": None}

    @settings(max_examples=ROUND_EXAMPLES, deadline=None, database=None,
              suppress_health_check=list(HealthCheck))
    @given(strategy)
    def one_round(example):
        state["current"] = example
        try:
            body(example)
        except BaseException:
            artifact_dir.mkdir(parents=True, exist_ok=True)
            (artifact_dir / f"{name}-crash.json").write_text(
                json.dumps({"target": name, "input": example}, default=repr, ensure_ascii=True), encoding="utf-8")
            raise

    end = time.monotonic() + seconds
    rounds = 0
    while True:
        one_round()
        rounds += 1
        if time.monotonic() >= end:
            return rounds


# --- harness self-test (AC-15) ------------------------------------------------------------------

def test_fuzz_harness_fails_and_saves_the_input_when_a_target_crashes(tmp_path):
    def crashing_target(example):
        if example == "boom":
            raise RuntimeError("seeded crash")
    with pytest.raises(Exception):
        fuzz_for("selftest", 5, st.sampled_from(["ok", "boom"]), crashing_target, tmp_path)
    saved = json.loads((tmp_path / "selftest-crash.json").read_text(encoding="utf-8"))
    assert saved["target"] == "selftest"
    assert saved["input"] == "boom"


def test_fuzz_harness_passes_a_target_that_never_crashes(tmp_path):
    assert fuzz_for("fine", 0, st.text(max_size=5), lambda e: None, tmp_path) >= 1
    assert not list(tmp_path.iterdir())


# --- shared fakes -------------------------------------------------------------------------------

class QuietCursor:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, sql, params=None):
        pass

    def fetchone(self):
        return self._rows

    def fetchall(self):
        return []

    def close(self):
        pass

    rowcount = 0


def fake_response(status, payload):
    r = MagicMock()
    r.status_code = status
    r.text = json.dumps(payload, default=repr)[:200]
    r.json = MagicMock(side_effect=lambda: payload)
    return r


@pytest.fixture
def web(monkeypatch):
    monkeypatch.setattr(server, "get_cursor", lambda: QuietCursor((2001,)))
    monkeypatch.setattr(server, "cnx", MagicMock(), raising=False)
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    monkeypatch.setenv("TOKEN_URL", "http://portal.invalid/token")
    monkeypatch.setenv("USER_API_URL", "http://portal.invalid/user")
    monkeypatch.setenv("AUTHORIZE_URL", "http://portal.invalid/authorize")
    monkeypatch.setitem(server.app.config, "TESTING", True)
    monkeypatch.setitem(server.app.config, "PROPAGATE_EXCEPTIONS", True)
    return server.app.test_client()


good_token = {"access_token": "synthetic"}
good_info = {"membershipType": "Full", "membershipExpiration": "2999-01-01", "membershipNumber": "US1"}


# --- target (a): query parameters ---------------------------------------------------------------

query_bytes = st.one_of(st.none(), st.binary(max_size=200), st.text(max_size=200).map(lambda s: s.encode("utf-8", "replace")))


def _q(name, value):
    return "" if value is None else f"{name}={quote_from_bytes(value)}"


@pytest.mark.skipif(not FUZZ_ON, reason="fuzz target: runs in the weekly fuzz job (MESBOT_FUZZ=1)")
def test_fuzz_oauth_query_parameters(web, monkeypatch):
    monkeypatch.setattr(server.requests, "post", lambda *a, **k: fake_response(200, good_token))
    monkeypatch.setattr(server.requests, "get", lambda *a, **k: fake_response(200, good_info))

    def body(ex):
        state, code, error, path = ex
        qs = "&".join(p for p in (_q("state", state), _q("code", code), _q("error", error)) if p)
        web.get(f"{path}?{qs}")

    fuzz_for("oauth-query", SECONDS, st.tuples(query_bytes, query_bytes, query_bytes,
                                               st.sampled_from(["/oauth/callback", "/oauth/authorize"])),
             body, ARTIFACT_DIR)


# --- target (b): portal JSON --------------------------------------------------------------------

json_values = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False, allow_infinity=False), st.text(max_size=30)),
    lambda children: st.one_of(st.lists(children, max_size=4), st.dictionaries(st.text(max_size=12), children, max_size=4)),
    max_leaves=12)
date_like = st.one_of(st.text(max_size=25), st.from_regex(r"[0-9]{4}-[0-9]{2}-[0-9]{2}([T ][0-9:]{0,8})?", fullmatch=True),
                      st.just("2026-02-30"), st.just(""), st.none(), st.integers())
user_infos = st.one_of(
    json_values,
    st.fixed_dictionaries({"membershipType": st.one_of(st.sampled_from(["Full", "Trial", "Monthly", "None"]), json_values),
                           "membershipExpiration": date_like,
                           "membershipNumber": json_values}))
tokens = st.one_of(json_values, st.fixed_dictionaries({"access_token": json_values}))


@pytest.mark.skipif(not FUZZ_ON, reason="fuzz target: runs in the weekly fuzz job (MESBOT_FUZZ=1)")
def test_fuzz_portal_json_handling(web, monkeypatch):
    box = {}
    monkeypatch.setattr(server.requests, "post", lambda *a, **k: fake_response(box["tstatus"], box["token"]))
    monkeypatch.setattr(server.requests, "get", lambda *a, **k: fake_response(box["ustatus"], box["info"]))

    def body(ex):
        box["token"], box["info"], box["tstatus"], box["ustatus"] = ex
        web.get("/oauth/callback?state=s&code=c")

    fuzz_for("portal-json", SECONDS, st.tuples(tokens, user_infos, st.sampled_from([200, 200, 200, 400, 500]),
                                               st.sampled_from([200, 200, 200, 401, 503])), body, ARTIFACT_DIR)


# --- target (c): on_message command text --------------------------------------------------------

COMMANDS = ["!auth", "!id", "!role", "!setlog", "!setver", "!setevent", "!clearevent"]
arg_text = st.one_of(st.text(max_size=80), st.from_regex(r"-?[0-9]{1,30}", fullmatch=True),
                     st.sampled_from(["<@123>", "<#456>", "٣٢١", "１２３", "９" * 40, "-1", "", "  ", "‮", "\x00"]))
command_text = st.tuples(st.sampled_from(COMMANDS), st.sampled_from(["", " ", "  ", "\t", "\n"]), arg_text,
                         st.booleans(), st.booleans())


def _msg(content, in_dm, admin, guild):
    author = MagicMock(spec=discord.User if in_dm else discord.Member)
    author.id = 7001
    author.guild_permissions = SimpleNamespace(administrator=admin)
    m = MagicMock(spec=discord.Message)
    m.content = content
    m.author = author
    m.guild = None if in_dm else guild
    m.channel = MagicMock(spec=discord.DMChannel if in_dm else discord.TextChannel)
    m.channel.id = 4001
    m.channel_mentions = [] if in_dm else [SimpleNamespace(id=4002)]
    m.reply = AsyncMock()
    return m


@pytest.mark.skipif(not FUZZ_ON, reason="fuzz target: runs in the weekly fuzz job (MESBOT_FUZZ=1)")
def test_fuzz_on_message_command_parsing(monkeypatch):
    role = MagicMock(spec=discord.Role)
    role.id, role.name = 3001, "Verified"
    guild = MagicMock(spec=discord.Guild)
    guild.id, guild.name, guild.roles = 1001, "G", [role]
    monkeypatch.setattr(main, "get_cursor", lambda: QuietCursor((1,)))
    monkeypatch.setattr(main, "cnx", MagicMock(), raising=False)
    client = main.MyClient(intents=main.intents)
    client._connection.user = SimpleNamespace(id=999)
    client.fetch_guild = AsyncMock(return_value=guild)
    client.on_member_join = AsyncMock()
    client.log_message = AsyncMock()

    def body(ex):
        cmd, sep, arg, in_dm, admin = ex
        asyncio.run(client.on_message(_msg(cmd + sep + arg, in_dm, admin, guild)))

    fuzz_for("on-message", SECONDS, command_text, body, ARTIFACT_DIR)
