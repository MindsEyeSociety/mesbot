"""Portal sign-in contract tests (FR-01, FR-02, AC-01, AC-02, SEC-06).

<<<<<<< HEAD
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
=======
A stub HTTP server plays the portal. ``/oauth/callback`` is driven through the Flask test client
against it; the database is a recording fake so nothing here needs MySQL. Every conforming
response the stub serves is checked against the checked-in schema first, and every
non-conforming one is checked to really violate it, so the schema and the cases cannot drift.

A response is "handled cleanly" when the route returns a 4xx/5xx and raises nothing: the app is
run with exception propagation on so an unhandled exception fails the test instead of turning
into an opaque 500.
"""
import json
from datetime import date, timedelta

import pytest
from conftest import FakeDB

import portal_stub
import schema_check
import server

SCHEMA = schema_check.load_schema()
TOKEN_SCHEMA = SCHEMA["token_response"]
USER_SCHEMA = SCHEMA["user_info_response"]
DISCORD_USER_ID = 424242
STATE = "11111111-2222-3333-4444-555555555555"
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
def web(monkeypatch):
<<<<<<< HEAD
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
=======
    """Flask test client with the state row present and a recording fake DB behind it."""
    db = FakeDB()
    db.responses = {"FROM user_states": [(DISCORD_USER_ID,)]}
    monkeypatch.setattr(server, "get_cursor", db.cursor)
    monkeypatch.setattr(server.time, "sleep", lambda *_: None)
    monkeypatch.setattr(server, "cnx", server.cnx)
    server.app.config["TESTING"] = True
    server.app.config["PROPAGATE_EXCEPTIONS"] = True
    client = server.app.test_client()
    client.db = db
    return client


def authorization_writes(db):
    return [(sql, p) for sql, p in db.executed if "INSERT INTO user_authorizations" in sql]


def callback(web, **query):
    query.setdefault("state", STATE)
    query.setdefault("code", "synthetic-code")
    return web.get("/oauth/callback", query_string=query)


def assert_clean_error(resp, web):
    assert 400 <= resp.status_code < 600, f"expected an error response, got {resp.status_code}"
    assert authorization_writes(web.db) == [], "an authorization row was written"


# ---------------------------------------------------------------------------------- AC-01 / FR-01

def test_schema_declares_the_fields_mesbot_reads():
    assert TOKEN_SCHEMA["required"] == ["access_token"]
    assert TOKEN_SCHEMA["properties"]["access_token"]["type"] == "string"
    assert set(USER_SCHEMA["required"]) == {"membershipType", "membershipExpiration", "membershipNumber"}
    assert USER_SCHEMA["properties"]["membershipExpiration"]["format"] == "date"
    assert USER_SCHEMA["properties"]["membershipExpiration"]["pattern"] == r"^\d{4}-\d{2}-\d{2}$"
    assert USER_SCHEMA["properties"]["membershipType"]["type"] == "string"
    assert USER_SCHEMA["properties"]["membershipNumber"]["type"] == "string"


@pytest.mark.parametrize("membership_type", ["Full", "Trial", "Monthly"])
def test_conforming_responses_complete_the_authorization(portal, web, membership_type):
    token = portal_stub.valid_token_response()
    info = portal_stub.valid_user_info(membershipType=membership_type)
    assert schema_check.conforms(token, TOKEN_SCHEMA)
    assert schema_check.conforms(info, USER_SCHEMA)
    portal.set_token(token)
    portal.set_userinfo(info)

    resp = callback(web)

    assert resp.status_code == 200
    writes = authorization_writes(web.db)
    assert len(writes) == 1
    assert tuple(writes[0][1]) == (DISCORD_USER_ID, info["membershipNumber"])
    assert len(portal.calls("POST", "/token")) == 1
    assert len(portal.calls("GET", "/userinfo")) == 1


def test_unknown_extra_fields_still_conform_and_are_accepted(portal, web):
    token = {**portal_stub.valid_token_response(), "token_type": "Bearer", "expires_in": 3600}
    info = portal_stub.valid_user_info(extra="x", nested={"a": [1, 2]}, nothing=None)
    assert schema_check.conforms(token, TOKEN_SCHEMA)
    assert schema_check.conforms(info, USER_SCHEMA)
    portal.set_token(token)
    portal.set_userinfo(info)

    resp = callback(web)

    assert resp.status_code == 200
    assert len(authorization_writes(web.db)) == 1


def test_the_bearer_token_from_the_token_response_is_sent_to_user_info(portal, web, monkeypatch):
    seen = {}
    real_get = server.requests.get

    def spy(url, headers=None, **kw):
        seen["auth"] = (headers or {}).get("Authorization")
        return real_get(url, headers=headers, **kw)

    monkeypatch.setattr(server.requests, "get", spy)
    callback(web)
    assert seen["auth"] == "Bearer synthetic-access-token"


# ---------------------------------------------------------------------------------- AC-02 (a)

J = lambda value: json.dumps(value).encode()  # noqa: E731

TOKEN_BREAKAGES = {
    "access_token_missing": (200, J({"token_type": "Bearer"})),
    "access_token_null": (200, J({"access_token": None})),
    "access_token_number": (200, J({"access_token": 12345})),
    "access_token_boolean": (200, J({"access_token": True})),
    "access_token_list": (200, J({"access_token": ["a"]})),
    "access_token_object": (200, J({"access_token": {"a": 1}})),
    "access_token_empty": (200, J({"access_token": ""})),
    "non_json_body": (200, b"<html>not json</html>"),
    "empty_body": (200, b""),
    "json_array": (200, J(["access_token"])),
    "json_string": (200, J("access_token")),
    "json_number": (200, J(7)),
    "json_null": (200, J(None)),
    "http_400": (400, J({"error": "invalid_grant"})),
    "http_401": (401, J({"error": "invalid_client"})),
    "http_403": (403, b"forbidden"),
    "http_404": (404, b"nope"),
    "http_500": (500, b"boom"),
    "http_502": (502, b"bad gateway"),
    "http_503": (503, J({"error": "unavailable"})),
}


@pytest.mark.parametrize("name", sorted(TOKEN_BREAKAGES))
def test_broken_token_response_is_an_error_and_user_info_is_not_called(portal, web, name):
    status, body = TOKEN_BREAKAGES[name]
    if status == 200:
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = None
        assert not schema_check.conforms(parsed, TOKEN_SCHEMA), "case must break the schema"
    portal.set_token(body, status=status)

    resp = callback(web)

    assert_clean_error(resp, web)
    assert portal.calls("GET", "/userinfo") == [], "user-info was requested after a bad token"


# ---------------------------------------------------------------------------------- AC-02 (b)

USER_BREAKAGES = {
    "membershipType_missing": (200, J({k: v for k, v in portal_stub.valid_user_info().items() if k != "membershipType"})),
    "membershipExpiration_missing": (200, J({k: v for k, v in portal_stub.valid_user_info().items() if k != "membershipExpiration"})),
    "membershipNumber_missing": (200, J({k: v for k, v in portal_stub.valid_user_info().items() if k != "membershipNumber"})),
    "membershipType_number": (200, J(portal_stub.valid_user_info(membershipType=7))),
    "membershipType_null": (200, J(portal_stub.valid_user_info(membershipType=None))),
    "membershipType_list": (200, J(portal_stub.valid_user_info(membershipType=["Full"]))),
    "membershipType_object": (200, J(portal_stub.valid_user_info(membershipType={"a": 1}))),
    "membershipExpiration_number": (200, J(portal_stub.valid_user_info(membershipExpiration=20991231))),
    "membershipExpiration_null": (200, J(portal_stub.valid_user_info(membershipExpiration=None))),
    "membershipExpiration_list": (200, J(portal_stub.valid_user_info(membershipExpiration=["2099-01-01"]))),
    "membershipExpiration_empty": (200, J(portal_stub.valid_user_info(membershipExpiration=""))),
    "membershipExpiration_impossible_date": (200, J(portal_stub.valid_user_info(membershipExpiration="2099-02-30"))),
    "membershipExpiration_with_time": (200, J(portal_stub.valid_user_info(membershipExpiration="2099-12-31T00:00:00"))),
    "membershipExpiration_other_format": (200, J(portal_stub.valid_user_info(membershipExpiration="31/12/2099"))),
    "membershipExpiration_text": (200, J(portal_stub.valid_user_info(membershipExpiration="not-a-date"))),
    "membershipNumber_number": (200, J(portal_stub.valid_user_info(membershipNumber=12345))),
    "membershipNumber_null": (200, J(portal_stub.valid_user_info(membershipNumber=None))),
    "membershipNumber_list": (200, J(portal_stub.valid_user_info(membershipNumber=["US1"]))),
    "non_json_body": (200, b"<html>login</html>"),
    "empty_body": (200, b""),
    "json_array": (200, J([portal_stub.valid_user_info()])),
    "json_string": (200, J("membershipType")),
    "json_number": (200, J(3)),
    "json_null": (200, J(None)),
    "http_400": (400, J({"error": "bad_request"})),
    "http_401": (401, J({"error": "invalid_token"})),
    "http_403": (403, b"forbidden"),
    "http_404": (404, b"missing"),
    "http_500": (500, b"boom"),
    "http_503": (503, J(portal_stub.valid_user_info())),
}


@pytest.mark.parametrize("name", sorted(USER_BREAKAGES))
def test_broken_user_info_response_is_an_error_and_writes_nothing(portal, web, name):
    status, body = USER_BREAKAGES[name]
    if status == 200:
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = None
        assert not schema_check.conforms(parsed, USER_SCHEMA), "case must break the schema"
    portal.set_token(portal_stub.valid_token_response())
    portal.set_userinfo(body, status=status)

    resp = callback(web)

    assert_clean_error(resp, web)


# -------------------------------------------------------------- expired / invalid membership (SEC-06)

def test_expired_membership_is_refused_with_a_reason(portal, web):
    expired = (date.today() - timedelta(days=30)).isoformat()
    info = portal_stub.valid_user_info(membershipExpiration=expired)
    assert schema_check.conforms(info, USER_SCHEMA)
    portal.set_userinfo(info)

    resp = callback(web)

    assert resp.status_code == 400
    assert "expired" in resp.get_data(as_text=True).lower()
    assert authorization_writes(web.db) == []


@pytest.mark.parametrize("membership_type", ["None", "DNR", "Expelled", "Resigned", "0", "", "full", "FULL", " Full"])
def test_invalid_membership_type_is_refused_with_a_reason(portal, web, membership_type):
    info = portal_stub.valid_user_info(membershipType=membership_type)
    assert schema_check.conforms(info, USER_SCHEMA)
    portal.set_userinfo(info)

    resp = callback(web)

    assert resp.status_code == 400
    assert "invalid membership" in resp.get_data(as_text=True).lower()
    assert authorization_writes(web.db) == []


def test_unknown_state_creates_no_authorization(portal, web):
    web.db.responses = {}  # no pending user_states row for this state
    resp = callback(web, state="not-a-known-state")
    assert resp.status_code == 400
    assert authorization_writes(web.db) == []


def test_missing_state_creates_no_authorization(portal, web):
    web.db.responses = {}
    resp = web.get("/oauth/callback", query_string={"code": "synthetic-code"})
    assert 400 <= resp.status_code < 600
    assert authorization_writes(web.db) == []


def test_portal_error_response_without_code_creates_no_authorization(portal, web):
    resp = web.get("/oauth/callback", query_string={"error": "access_denied", "state": STATE})
    assert resp.status_code == 400
    assert "access_denied" in resp.get_data(as_text=True)
    assert authorization_writes(web.db) == []
    assert portal.requests == []


def test_callback_without_code_or_error_is_a_clean_400(portal, web):
    resp = web.get("/oauth/callback")
    assert resp.status_code == 400
    assert portal.requests == []


# -------------------------------------------------------------------------------- /oauth/authorize

def test_authorize_redirects_to_the_portal_with_the_state(portal, web):
    resp = web.get("/oauth/authorize", query_string={"state": STATE})
    assert resp.status_code in (301, 302, 303, 307, 308)
    location = resp.headers["Location"]
    assert location.startswith(portal.base + "/authorize?")
    assert f"state={STATE}" in location
    assert "response_type=code" in location
    assert "client_id=synthetic-client" in location
>>>>>>> 6856d03be7a08ade9c5786f43c86fa02265e4d15
