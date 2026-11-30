#!/usr/bin/python3

import re
import time
import requests
from markupsafe import escape
import mysql.connector
from mysql.connector import errorcode
import os
from dotenv import load_dotenv
from urllib.parse import urlencode, urlparse, parse_qs
from flask import Flask, request, redirect
from datetime import datetime, timezone, timedelta
import logging

load_dotenv()

logging.basicConfig(
    level=getattr(logging, os.getenv('LOG_LEVEL', 'INFO').upper(), logging.INFO),
    format='%(asctime)s %(levelname)s %(name)s: %(message)s'
)
logger = logging.getLogger(__name__)

app = Flask(__name__)


VALID_MEMBERSHIP_TYPES = frozenset({"Full", "Trial", "Monthly"})
"""Portal ``membershipType`` values that entitle a member to Discord access.

Mirrors the types the portal actually issues to paying//trialling members. The portal also
carries ``None`` (registered, never bought a membership), ``DNR``, ``Expelled``, ``Resigned``
and legacy junk (``0``, NULL) — none of which may verify. ``Monthly`` is a real, current
subscription tier and belongs here: omitting it silently locked active subscribers out of
Discord with a message telling them to get a membership they already had.

Membership *validity* is a separate check: :func:`is_membership_expired` still gates on the
expiration date, so a lapsed Monthly/Full/Trial member is rejected on that basis instead.
"""


def db_connect():
    """Open a MySQL connection for the OAuth server, with autocommit ON.

    ``autocommit=True`` is load-bearing, not a style choice. mysql-connector defaults it to
    False, and the server runs REPEATABLE READ, so a connection's first SELECT pins a consistent
    snapshot that survives until the transaction ends — making rows committed by the *other*
    process (main.py's loops) invisible to this one. Autocommit ends each statement's
    transaction, so every query reads fresh data. The explicit ``cnx.commit()`` after the
    ``user_authorizations`` write remains correct (it becomes a no-op).

    @return An open ``mysql.connector`` connection to the bot database.
    @throws mysql.connector.Error if the database cannot be reached.
    @see main.py's ``db_connect`` — the same fix on the bot side of the same database.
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


def is_membership_type_valid(membership_type) -> bool:
    """Report whether a portal ``membershipType`` entitles the member to Discord access.

    @param membership_type: The portal's ``membershipType`` for the member — any of the values
        the portal issues (``"Full"``, ``"Trial"``, ``"Monthly"``, ``"None"``, ``"DNR"``,
        ``"Expelled"``, ``"Resigned"``), or None/absent for records that never had one.
    @return True if the type is one of :data:`VALID_MEMBERSHIP_TYPES`.

    Example: ``is_membership_type_valid("Monthly")`` → ``True``;
    ``is_membership_type_valid("None")`` → ``False``.
    """
    return membership_type in VALID_MEMBERSHIP_TYPES


MEMBERSHIP_EXPIRATION_RE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
"""Exact shape of the portal's ``membershipExpiration`` (``YYYY-MM-DD``).

``strptime`` alone also accepts ``2026-1-5``; the portal contract
(``docs/contracts/portal-oauth-responses.schema.json``) allows only the zero-padded form.
"""

PORTAL_TIMEOUT_SECONDS = 15
"""Per-request timeout for the portal token and user-info calls; without one a hung portal
holds a Flask worker forever."""

PORTAL_ERROR_MESSAGE = "Error: the membership portal could not verify you right now. Please try again later."


def parse_membership_expiration(value):
    """Parse the portal ``membershipExpiration`` into a date, strictly.

    @param value: The raw JSON value from the portal user-info response.
    @return A ``datetime.date``, or ``None`` when the value is not a string in exact
        ``YYYY-MM-DD`` form or names an impossible date (``2026-02-30``).

    Example: ``parse_membership_expiration("2026-03-01")`` -> ``date(2026, 3, 1)``;
    ``parse_membership_expiration("2026-03-01T00:00:00")`` -> ``None``.
    """
    if not isinstance(value, str) or not MEMBERSHIP_EXPIRATION_RE.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def is_membership_expired(membership_expiration: str) -> bool:
    """Report whether a ``YYYY-MM-DD`` membership expiration is in the past.

    @param membership_expiration: The portal ``membershipExpiration`` string.
    @return True if midnight of the expiration date is before now.
    @throws ValueError if the value is not a valid ``YYYY-MM-DD`` date; ``oauth_callback``
        validates it with :func:`parse_membership_expiration` first.
    """
    expiration = parse_membership_expiration(membership_expiration)
    if expiration is None:
        raise ValueError(f"membershipExpiration is not a YYYY-MM-DD date: {membership_expiration!r}")
    # Unchanged rule: midnight of the expiration date against now, so a membership expiring
    # today already counts as expired here (main.py's SQL treats it as valid until tomorrow).
    return datetime.combine(expiration, datetime.min.time()) < datetime.today()


def _portal_json_object(response):
    """Return the response body as a dict, or None if it is not a JSON object."""
    try:
        body = response.json()
    except ValueError:  # requests' JSONDecodeError subclasses ValueError
        return None
    return body if isinstance(body, dict) else None


def validate_token_response(body):
    """Return the ``access_token`` from a portal token response, or None if it breaks the contract.

    @param body: The decoded JSON body (any type).
    @return The access token, or None when ``body`` is not an object or ``access_token`` is
        missing, not a string, or empty.
    @see docs/contracts/portal-oauth-responses.schema.json (``tokenResponse``)
    """
    if not isinstance(body, dict):
        return None
    token = body.get("access_token")
    if not isinstance(token, str) or not token:
        return None
    return token


def validate_user_info_fields(body):
    """Check the user-info fields other than ``membershipType`` against the portal contract.

    ``membershipType`` is checked first, on its own, so a registered non-member (whose other
    fields may be empty) gets the "invalid membership" message rather than a generic error.

    @param body: The decoded user-info object.
    @return True when ``membershipExpiration`` is a valid ``YYYY-MM-DD`` date and
        ``membershipNumber`` is a non-empty string.
    @see docs/contracts/portal-oauth-responses.schema.json (``userInfoResponse``)
    """
    if parse_membership_expiration(body.get("membershipExpiration")) is None:
        return False
    number = body.get("membershipNumber")
    return isinstance(number, str) and bool(number.strip())


def _text(body, status):
    # Plain text, so nothing echoed back (the error query parameter included) renders as HTML.
    return body, status, {"Content-Type": "text/plain; charset=utf-8"}



PORTAL_TIMEOUT_SECONDS = 10
"""Upper bound on each portal HTTP call, so a hung portal can't pin a web worker forever."""

# strptime alone also accepts unpadded parts such as "2030-1-5"; the portal contract is strict
# zero-padded YYYY-MM-DD, and [0-9] (not \d) keeps non-ASCII digits out.
_EXPIRATION_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_USER_INFO_STRING_FIELDS = ("membershipType", "membershipExpiration", "membershipNumber")


def _json_object(response):
    """Return the response body as a dict, or None when it is not a JSON object."""
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _user_info_conforms(user_info) -> bool:
    """Check a user-info body against the portal contract (docs: tests/contracts/portal_schema.json).

    Every required field must be a string and ``membershipExpiration`` a real calendar date in
    ``YYYY-MM-DD``. Extra fields are allowed.
    """
    if not isinstance(user_info, dict):
        return False
    for field in _USER_INFO_STRING_FIELDS:
        if not isinstance(user_info.get(field), str):
            return False
    expiration = user_info["membershipExpiration"]
    if not _EXPIRATION_PATTERN.fullmatch(expiration):
        return False
    try:
        datetime.strptime(expiration, "%Y-%m-%d")
    except ValueError:
        return False
    return True

@app.route("/oauth/callback")
def oauth_callback():
    """Complete the OAuth flow and record the member's authorization.

    Exchanges the authorization ``code`` for an access token, fetches the member's
    portal profile, and rejects anyone whose membership type is not in
    :data:`VALID_MEMBERSHIP_TYPES`, or whose membership has expired. On success it
    upserts a row into ``user_authorizations`` keyed by the Discord user id resolved
    from the pending ``user_states`` row (matched by ``state`` within a 15-minute
    window).

    Both portal responses are checked against the portal contract
    (``docs/contracts/portal-oauth-responses.schema.json``). A response that breaks it
    (a non-200 status, a non-JSON body, JSON that isn't an object, a missing or wrongly
    typed field, a malformed date) ends the request with an error and no authorization.
    A bad token response stops before the user-info endpoint is called.

    It deliberately does NOT delete the ``user_states`` row: the bot's
    ``check_user_states`` loop relies on that row to discover the new authorization,
    assign the configured role, post the welcome message, and then remove the row
    itself. See the inline note below.

    @return A Flask ``(body, status, headers)`` tuple with a plain-text body: ``"Success"``
        and 200 on success; 400 for a missing code or state, a portal-reported ``error``,
        an invalid or expired membership, or an expired/unknown state link; 500 when the
        portal fails or breaks its contract; 503 when the database is unavailable.
    """
    state = request.args.get("state")
    code = request.args.get("code")
    if not code:
        error = request.args.get("error")
        if error:
<<<<<<< HEAD
            # The error value comes straight from the query string; escape it so the
            # reply can't carry injected HTML back to the member's browser.
            return f"Error: {escape(error)}", 400
        return "Error: No code provided in the URL.", 400
=======
            return _text(f"Error: {error[:200]}", 400)
        return _text("Error: No code provided in the URL.", 400)
    if not state:
        # No pending sign-in can match without a state, so don't spend the code at the portal.
        return _text("Error: expired link. Request a new link from MESBot with the !auth command.", 400)
>>>>>>> 2b40e04aff45254eada6a8d35b48e0e781d11175

    # Exchange auth code for access token
    CLIENT_ID=os.getenv('CLIENT_ID')
    CLIENT_SECRET=os.getenv('CLIENT_SECRET')
    REDIRECT_URI=os.getenv('REDIRECT_URI')
    TOKEN_URL=os.getenv('TOKEN_URL')
    data = {
        'client_id': CLIENT_ID,
        'client_secret': CLIENT_SECRET,
        'code': code,
        'redirect_uri': REDIRECT_URI,
        'grant_type': 'authorization_code'
    }

<<<<<<< HEAD
    # Portal bodies are logged, never echoed to the browser: they are outside content
    # and could carry markup or internal detail.
    try:
        response = requests.post(TOKEN_URL, data=data, timeout=PORTAL_TIMEOUT_SECONDS)
    except requests.RequestException as e:
        logger.error("Error reaching the portal token endpoint: %s", type(e).__name__)
        return "Error fetching token from the portal. Please try again later.", 502
=======
    try:
        response = requests.post(TOKEN_URL, data=data, timeout=PORTAL_TIMEOUT_SECONDS)
    except requests.RequestException as e:
        logger.error("Token request to the portal failed: %s", type(e).__name__)
        return _text(PORTAL_ERROR_MESSAGE, 500)
>>>>>>> 2b40e04aff45254eada6a8d35b48e0e781d11175

    # Portal bodies are logged (truncated) but never echoed to the browser.
    if response.status_code != 200:
<<<<<<< HEAD
        logger.error("Error fetching token: HTTP %s %s", response.status_code, response.text)
        return "Error fetching token from the portal. Please try again later.", 502

    token_data = _json_object(response)
    access_token = token_data.get('access_token') if token_data is not None else None

    if not isinstance(access_token, str) or not access_token:
        logger.error("Token response from the portal has no usable access_token")
        return "Error: No access token received", 502
=======
        logger.error("Error fetching token: HTTP %s %.200r", response.status_code, response.text)
        return _text(PORTAL_ERROR_MESSAGE, 500)

    access_token = validate_token_response(_portal_json_object(response))
    if not access_token:
        logger.error("Portal token response broke the contract: no usable access_token")
        return _text(PORTAL_ERROR_MESSAGE, 500)
>>>>>>> 2b40e04aff45254eada6a8d35b48e0e781d11175

    # Use the access token to get user info
    try:
        user_info_response = requests.get(
            os.getenv('USER_API_URL'),
            headers={'Authorization': f'Bearer {access_token}'},
            timeout=PORTAL_TIMEOUT_SECONDS,
        )
    except requests.RequestException as e:
<<<<<<< HEAD
        logger.error("Error reaching the portal user-info endpoint: %s", type(e).__name__)
        return "Error fetching user info from the portal. Please try again later.", 502

    if user_info_response.status_code != 200:
        logger.error("Error fetching user info: HTTP %s %s", user_info_response.status_code, user_info_response.text)
        return "Error fetching user info from the portal. Please try again later.", 502

    user_info = _json_object(user_info_response)
    if user_info is None:
        logger.error("User info from the portal is not a JSON object")
        return "Error: unreadable member profile from the portal. Please try again later.", 502
=======
        logger.error("User-info request to the portal failed: %s", type(e).__name__)
        return _text(PORTAL_ERROR_MESSAGE, 500)

    if user_info_response.status_code != 200:
        logger.error("Error fetching user info: HTTP %s %.200r", user_info_response.status_code, user_info_response.text)
        return _text(PORTAL_ERROR_MESSAGE, 500)

    user_info = _portal_json_object(user_info_response)
    if user_info is None:
        logger.error("Portal user-info response broke the contract: not a JSON object")
        return _text(PORTAL_ERROR_MESSAGE, 500)
>>>>>>> 2b40e04aff45254eada6a8d35b48e0e781d11175
    logger.debug("OAuth callback state: %s", state)
    logger.debug("User info from portal: %s", user_info)
    if not _user_info_conforms(user_info):
        logger.error("User info from the portal breaks the contract")
        return "Error: unreadable member profile from the portal. Please try again later.", 502
    membership_type = user_info.get('membershipType')
    if membership_type is not None and not isinstance(membership_type, str):
        logger.error("Portal user-info response broke the contract: membershipType is a %s", type(membership_type).__name__)
        return _text(PORTAL_ERROR_MESSAGE, 500)
    if is_membership_type_valid(membership_type):
        logger.debug("Valid membership for state %s", state)
    else:
        logger.warning("Invalid membership type %r for state %s", membership_type, state)
        return _text("Invalid membership, you must have a Full, Trial or Monthly membership", 400)
    if not validate_user_info_fields(user_info):
        logger.error("Portal user-info response broke the contract: bad membershipExpiration or membershipNumber")
        return _text(PORTAL_ERROR_MESSAGE, 500)
    if(is_membership_expired(user_info['membershipExpiration'])):
        logger.debug("Membership expired: %s exp %s", user_info['membershipNumber'], user_info['membershipExpiration'])
        return _text("Membership expired. Please renew your membership and try again.", 400)
    MAX_RETRIES = 5
    DELAY_SECONDS = 0.2
    try:
        cursor=get_cursor()
    except mysql.connector.Error as e:
        logger.error("DB unavailable in oauth_callback: %s", e)
        return _text("Service temporarily unavailable", 503)
    try:
        for attempt in range(MAX_RETRIES):
            cursor.execute(
                "SELECT user_id FROM user_states WHERE state = %s AND timestamp > %s",
                (state, datetime.now(timezone.utc) - timedelta(minutes=15))
            )
            logger.debug("Looking up state in user_states")
            result = cursor.fetchone()
            cursor.fetchall()
            logger.debug("State lookup result found: %s", result is not None)
            if result: #if we find it, then stop here
                break
            if attempt < MAX_RETRIES - 1:
                time.sleep(DELAY_SECONDS)
        if not result:
            return _text("Error: expired link. Request a new link from MESBot with the !auth command. Link is only valid for 5 minutes for security purposes.", 400)
        user_id = result[0]
        cursor.execute(
                "INSERT INTO user_authorizations (discord_user_id, last_authorized, access_token) VALUES (%s, CURRENT_TIMESTAMP, %s) "
                "ON DUPLICATE KEY UPDATE last_authorized = CURRENT_TIMESTAMP",
                (user_id, user_info['membershipNumber'])
        )
        # NOTE: do not delete the user_states row here. The bot's check_user_states loop
        # joins user_authorizations -> user_states -> server_roles to discover that this
        # user just authorized, assigns the configured role + posts the welcome, and then
        # deletes the user_states row itself (within <=60s). Deleting it here removes the
        # row before the loop can ever match it, leaving already-present members without
        # their role. Single-use of the state is preserved by that prompt cleanup and the
        # 15-minute timestamp window checked above.
        cnx.commit()
    except mysql.connector.Error as e:
        logger.error("DB error in oauth_callback: %s", e)
        return _text("Service temporarily unavailable", 503)
    finally:
        cursor.close()
    return _text("Success", 200)


@app.route("/oauth/authorize")
def oauth_authorize():
    #pull out state from the discord bot so we can match up the user at the end
    state = request.args.get("state")
    if not state:
        # Otherwise the portal is sent the literal state "None", which can never match.
        return _text("Error: expired link. Request a new link from MESBot with the !auth command.", 400)
    #redirect user to the oauth2 url
    AUTHORIZE_URL=os.getenv('AUTHORIZE_URL')
    CLIENT_ID=os.getenv('CLIENT_ID')
    REDIRECT_URI=os.getenv('REDIRECT_URI')
    auth_url = f"{AUTHORIZE_URL}?{urlencode({'client_id': CLIENT_ID, 'redirect_uri': REDIRECT_URI, 'response_type': 'code', 'state': state})}"
    logger.debug("Redirecting to OAuth provider for state %s", state)
    return redirect(auth_url)



try:
  cnx = db_connect()
except mysql.connector.Error as err:
  if err.errno == errorcode.ER_ACCESS_DENIED_ERROR:
    logger.critical("DB auth failed: bad credentials")
  elif err.errno == errorcode.ER_BAD_DB_ERROR:
    logger.critical("DB auth failed: database not found")
  else:
    logger.critical("DB connection error: %s", err)

#cursor=cnx.cursor()

if __name__ == "__main__":
    app.run(host="::", port=5000)
