"""Portal sign-in contract support (FR-01, FR-02): schema checker, example generator, stub portal.

The schema lives in ``tests/contracts/portal_schema.json``. ``jsonschema`` is not a project
dependency, so ``validate`` below implements the small subset the schema uses: ``type``,
``required``, ``properties``, ``minLength`` and ``pattern``, plus a real-calendar check for
``format: date``.
"""
import datetime
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCHEMA = json.loads((Path(__file__).resolve().parent / "contracts" / "portal_schema.json").read_text(encoding="utf-8"))
TOKEN_SCHEMA = SCHEMA["token_response"]
USER_INFO_SCHEMA = SCHEMA["user_info_response"]

_TYPES = {"object": dict, "string": str, "array": list, "number": (int, float), "integer": int, "boolean": bool}


def validate(instance, schema):
    """Return a list of schema violations (empty when ``instance`` conforms)."""
    errors = []
    t = schema.get("type")
    if t:
        py = _TYPES[t]
        ok = isinstance(instance, py) and not (t in ("number", "integer") and isinstance(instance, bool))
        if not ok:
            return [f"expected {t}, got {type(instance).__name__}"]
    if isinstance(instance, dict):
        for name in schema.get("required", []):
            if name not in instance:
                errors.append(f"missing required field {name}")
        for name, sub in schema.get("properties", {}).items():
            if name in instance:
                errors += [f"{name}: {e}" for e in validate(instance[name], sub)]
    if isinstance(instance, str):
        if len(instance) < schema.get("minLength", 0):
            errors.append("too short")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errors.append("does not match pattern")
        if schema.get("format") == "date" and not errors:
            try:
                datetime.datetime.strptime(instance, "%Y-%m-%d")
            except ValueError:
                errors.append("not a real calendar date")
    return errors


def conforming_token():
    return {"access_token": "synthetic-access-token", "token_type": "Bearer", "expires_in": 3600}


def conforming_user_info(expiration=None, membership_type="Full", number="US0000000001"):
    if expiration is None:
        expiration = (datetime.date.today() + datetime.timedelta(days=365)).strftime("%Y-%m-%d")
    return {"membershipType": membership_type, "membershipExpiration": expiration, "membershipNumber": number}


class Reply:
    """What the stub returns for one endpoint: a status and either JSON or raw bytes."""

    def __init__(self, status=200, json_body=None, raw=None):
        self.status = status
        self.raw = raw if raw is not None else json.dumps(json_body).encode()


class StubPortal:
    """A local HTTP server that plays the portal's token and user-info endpoints.

    Records every request path so a test can assert that the user-info endpoint was (not) called.
    """

    def __init__(self):
        self.token_reply = Reply(200, conforming_token())
        self.user_reply = Reply(200, conforming_user_info())
        self.requests = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self, reply):
                self.send_response(reply.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply.raw)))
                self.end_headers()
                self.wfile.write(reply.raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                stub.requests.append(("POST", self.path))
                self._serve(stub.token_reply)

            def do_GET(self):
                stub.requests.append(("GET", self.path))
                self._serve(stub.user_reply)

            def log_message(self, *args):
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def base(self):
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    @property
    def token_url(self):
        return self.base + "/token"

    @property
    def user_url(self):
        return self.base + "/userinfo"

    def user_info_requests(self):
        return [r for r in self.requests if r[1].startswith("/userinfo")]

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._httpd.shutdown()
        self._httpd.server_close()
