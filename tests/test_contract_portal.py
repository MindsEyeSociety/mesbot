"""Portal sign-in contract tests (FR-01, FR-02, AC-01, AC-02, SEC-06).

A local stub HTTP server plays the portal. ``/oauth/callback`` runs through the Flask test client
against it. The database is a fake cursor, so these tests need no MySQL and never reach a live
portal. "No authorization row" means no ``INSERT INTO user_authorizations`` was executed.
"""
import json
from urllib.parse import parse_qs, urlparse

import pytest

import server
import support_portal as sp

pytestmark = pytest.mark.contract

GOOD_STATE = "state-known"
DISCORD_USER = 2001


class FakeServerCursor:
    """Answers the state lookup for ``GOOD_STATE`` and records every statement."""

    def __init__(self, log):
        self.log = log
        self._row = None

    def execute(self, sql, params=None):
        self.log.append((sql, params))
        self._row = None
        if sql.startswith("SELECT user_id FROM user_states"):
            self._row = (DISCORD_USER,) if params and params[0] == GOOD_STATE else None

    def fetchone(self):
        return self._row

    def fetchall(self):
        return []

    def close(self):
        pass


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
def web(monkeypatch):
    """Flask test client with a fake DB. Returns ``(client, sql_log)``."""
    log = []
    monkeypatch.setattr(server, "get_cursor", lambda: FakeServerCursor(log))
    monkeypatch.setattr(server, "cnx", type("C", (), {"commit": lambda self: None})(), raising=False)
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    monkeypatch.setitem(server.app.config, "TESTING", True)
    monkeypatch.setitem(server.app.config, "PROPAGATE_EXCEPTIONS", True)
    return server.app.test_client(), log


def auth_rows(log):
    return [e for e in log if e[0].startswith("INSERT INTO user_authorizations")]


def callback(client, state=GOOD_STATE, code="auth-code", extra=""):
    q = []
    if state is not None:
        q.append(f"state={state}")
    if code is not None:
        q.append(f"code={code}")
    return client.get("/oauth/callback?" + "&".join(q) + extra)


# --- FR-01: the schema --------------------------------------------------------------------------

def test_schema_declares_the_fields_mesbot_reads():
    assert sp.TOKEN_SCHEMA["required"] == ["access_token"]
    assert sp.TOKEN_SCHEMA["properties"]["access_token"]["type"] == "string"
    props = sp.USER_INFO_SCHEMA["properties"]
    assert set(sp.USER_INFO_SCHEMA["required"]) == {"membershipType", "membershipExpiration", "membershipNumber"}
    assert props["membershipType"]["type"] == "string"
    assert props["membershipNumber"]["type"] == "string"
    assert props["membershipExpiration"]["type"] == "string"
    assert props["membershipExpiration"]["format"] == "date"


def test_generated_conforming_responses_conform():
    assert sp.validate(sp.conforming_token(), sp.TOKEN_SCHEMA) == []
    assert sp.validate(sp.conforming_user_info(), sp.USER_INFO_SCHEMA) == []


# --- AC-01 --------------------------------------------------------------------------------------

def test_conforming_responses_complete_the_authorization(portal, web):
    client, log = web
    assert sp.validate(portal.token_reply and json.loads(portal.token_reply.raw), sp.TOKEN_SCHEMA) == []
    resp = callback(client)
    assert resp.status_code == 200
    rows = auth_rows(log)
    assert len(rows) == 1
    assert rows[0][1] == (DISCORD_USER, "US0000000001")
    assert [m for m, _ in portal.requests] == ["POST", "GET"]


@pytest.mark.parametrize("mtype", ["Full", "Trial", "Monthly"])
def test_every_valid_membership_type_is_accepted(portal, web, mtype):
    client, log = web
    portal.user_reply = sp.Reply(200, sp.conforming_user_info(membership_type=mtype))
    assert callback(client).status_code == 200
    assert len(auth_rows(log)) == 1


def test_extra_unknown_fields_still_conform_and_are_accepted(portal, web):
    """Spec section 6: extra fields conform to the schema and must still be accepted."""
    client, log = web
    token = sp.conforming_token()
    token["something_new"] = {"a": 1}
    info = sp.conforming_user_info()
    info.update({"firstName": "Synthetic", "extra": [1, 2, 3]})
    assert sp.validate(token, sp.TOKEN_SCHEMA) == [] and sp.validate(info, sp.USER_INFO_SCHEMA) == []
    portal.token_reply = sp.Reply(200, token)
    portal.user_reply = sp.Reply(200, info)
    assert callback(client).status_code == 200
    assert len(auth_rows(log)) == 1


# --- AC-02 (a): broken token responses ----------------------------------------------------------

TOKEN_BREAKAGES = {
    "access_token_missing": sp.Reply(200, {"token_type": "Bearer"}),
    "access_token_null": sp.Reply(200, {"access_token": None}),
    "access_token_number": sp.Reply(200, {"access_token": 12345}),
    "access_token_empty": sp.Reply(200, {"access_token": ""}),
    "non_json_body": sp.Reply(200, raw=b"<html>not json</html>"),
    "json_array": sp.Reply(200, [{"access_token": "x"}]),
    "json_string": sp.Reply(200, "access_token"),
    "http_400": sp.Reply(400, {"error": "invalid_grant"}),
    "http_401": sp.Reply(401, {"error": "invalid_client"}),
    "http_403": sp.Reply(403, {"error": "forbidden"}),
    "http_500": sp.Reply(500, {"error": "server"}),
    "http_503": sp.Reply(503, raw=b"Service Unavailable"),
}


@pytest.mark.parametrize("case", list(TOKEN_BREAKAGES))
def test_broken_token_response_is_an_error_and_never_reaches_user_info(portal, web, case):
    client, log = web
    reply = TOKEN_BREAKAGES[case]
    portal.token_reply = reply
    if reply.status == 200:
        try:
            body = json.loads(reply.raw)
        except ValueError:
            body = None
        assert body is None or sp.validate(body, sp.TOKEN_SCHEMA), "test case must break the schema"
    resp = callback(client)
    assert 400 <= resp.status_code < 600
    assert auth_rows(log) == []
    assert portal.user_info_requests() == []


# --- AC-02 (b): broken user-info responses ------------------------------------------------------

def _info_without(field):
    info = sp.conforming_user_info()
    del info[field]
    return sp.Reply(200, info)


def _info_with(field, value):
    info = sp.conforming_user_info()
    info[field] = value
    return sp.Reply(200, info)


USER_INFO_BREAKAGES = {
    "membershipType_missing": _info_without("membershipType"),
    "membershipExpiration_missing": _info_without("membershipExpiration"),
    "membershipNumber_missing": _info_without("membershipNumber"),
    "membershipType_number": _info_with("membershipType", 7),
    "membershipType_list": _info_with("membershipType", ["Full"]),
    "membershipType_object": _info_with("membershipType", {"v": "Full"}),
    "membershipExpiration_number": _info_with("membershipExpiration", 20301231),
    "membershipExpiration_list": _info_with("membershipExpiration", ["2030-12-31"]),
    "membershipNumber_number": _info_with("membershipNumber", 123456),
    "membershipNumber_null": _info_with("membershipNumber", None),
    "membershipNumber_object": _info_with("membershipNumber", {"n": 1}),
    "expiration_null": _info_with("membershipExpiration", None),
    "expiration_empty": _info_with("membershipExpiration", ""),
    "expiration_wrong_format": _info_with("membershipExpiration", "31/12/2030"),
    "expiration_impossible_date": _info_with("membershipExpiration", "2030-02-30"),
    "expiration_with_time": _info_with("membershipExpiration", "2030-12-31T00:00:00"),
    "non_json_body": sp.Reply(200, raw=b"not json at all"),
    "json_array": sp.Reply(200, [sp.conforming_user_info()]),
    "json_string": sp.Reply(200, "membershipType"),
    "http_400": sp.Reply(400, {"error": "bad request"}),
    "http_401": sp.Reply(401, {"error": "unauthorized"}),
    "http_404": sp.Reply(404, {"error": "no such user"}),
    "http_500": sp.Reply(500, {"error": "server"}),
    "http_502": sp.Reply(502, raw=b"Bad Gateway"),
}


@pytest.mark.parametrize("case", list(USER_INFO_BREAKAGES))
def test_broken_user_info_response_is_an_error_and_writes_no_authorization(portal, web, case):
    client, log = web
    reply = USER_INFO_BREAKAGES[case]
    portal.user_reply = reply
    if reply.status == 200:
        try:
            body = json.loads(reply.raw)
        except ValueError:
            body = None
        assert body is None or sp.validate(body, sp.USER_INFO_SCHEMA), "test case must break the schema"
    resp = callback(client)
    assert 400 <= resp.status_code < 600
    assert auth_rows(log) == []
    assert len(portal.user_info_requests()) == 1  # the token was good, so user-info was asked once


# --- SEC-06: security-relevant failure paths create no authorization ---------------------------

@pytest.mark.parametrize("state", [None, "state-unknown", "", "x" * 5000, "%ff%fe"])
def test_missing_or_unknown_state_creates_no_authorization(portal, web, state):
    client, log = web
    resp = callback(client, state=state)
    assert 400 <= resp.status_code < 500
    assert auth_rows(log) == []


def test_portal_error_response_without_code_is_a_400_and_calls_no_portal(portal, web):
    client, log = web
    resp = client.get("/oauth/callback?error=access_denied&state=" + GOOD_STATE)
    assert resp.status_code == 400
    assert b"access_denied" in resp.data
    assert auth_rows(log) == [] and portal.requests == []


def test_no_code_and_no_error_is_a_400(portal, web):
    client, log = web
    resp = client.get("/oauth/callback")
    assert resp.status_code == 400
    assert auth_rows(log) == [] and portal.requests == []


def test_error_alongside_code_does_not_crash(portal, web):
    client, _ = web
    resp = client.get(f"/oauth/callback?state={GOOD_STATE}&code=abc&error=access_denied")
    assert resp.status_code < 600


@pytest.mark.parametrize("query", ["code=%ff%fe&state=%ff", "code=" + "a" * 20000 + "&state=s", "code=%00&state=%00"])
def test_odd_query_values_do_not_crash(portal, web, query):
    client, log = web
    resp = client.get("/oauth/callback?" + query)
    assert resp.status_code < 600
    assert auth_rows(log) == []


def test_expired_membership_creates_no_authorization_and_says_why(portal, web):
    client, log = web
    portal.user_reply = sp.Reply(200, sp.conforming_user_info(expiration="2001-01-01"))
    resp = callback(client)
    assert resp.status_code == 400
    assert b"expired" in resp.data.lower()
    assert auth_rows(log) == []


@pytest.mark.parametrize("mtype", ["None", "DNR", "Expelled", "Resigned", "0", ""])
def test_invalid_membership_type_creates_no_authorization(portal, web, mtype):
    client, log = web
    portal.user_reply = sp.Reply(200, sp.conforming_user_info(membership_type=mtype))
    resp = callback(client)
    assert resp.status_code == 400
    assert b"Invalid membership" in resp.data
    assert auth_rows(log) == []


# --- /oauth/authorize ---------------------------------------------------------------------------

def test_authorize_redirects_to_the_portal_with_the_state(portal, web):
    client, _ = web
    resp = client.get("/oauth/authorize?state=abc123")
    assert resp.status_code == 302
    loc = urlparse(resp.headers["Location"])
    assert (loc.scheme + "://" + loc.netloc + loc.path) == portal.base + "/authorize"
    q = parse_qs(loc.query)
    assert q["state"] == ["abc123"]
    assert q["response_type"] == ["code"]
    assert q["client_id"] == ["test-client"]
    assert q["redirect_uri"] == ["http://localhost/oauth/callback"]


@pytest.mark.parametrize("query", ["", "?state=", "?state=%ff%fe", "?state=" + "z" * 20000, "?state=a&state=b"])
def test_authorize_does_not_crash_on_odd_state(portal, web, query):
    client, _ = web
    assert client.get("/oauth/authorize" + query).status_code < 600
