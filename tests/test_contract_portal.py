"""Portal sign-in contract tests (FR-01, FR-02, AC-01, AC-02, SEC-06).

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
def web(monkeypatch):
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
