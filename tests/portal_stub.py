"""A local HTTP server that plays the MES portal for the contract and integration tests.

It serves the OAuth token endpoint (POST ``/token``) and the user-info endpoint (GET
``/userinfo``) with whatever status and body a test configures, and records every request so a
test can assert, for example, that user-info was never called after a bad token. It binds to
127.0.0.1 on a free port: nothing outside the machine is contacted.
"""
import json
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import schema_check

SCHEMA = schema_check.load_schema()


def future_date(days=365):
    return (date.today() + timedelta(days=days)).isoformat()


def valid_token_response():
    body = {"access_token": "synthetic-access-token"}
    assert schema_check.conforms(body, SCHEMA["token_response"])
    return body


def valid_user_info(**overrides):
    """A schema-conforming user-info body for a current member (synthetic data only)."""
    body = {
        "membershipType": "Full",
        "membershipExpiration": future_date(),
        "membershipNumber": "US0000000001",
    }
    body.update(overrides)
    return body


class PortalStub:
    def __init__(self):
        self.token = (200, json.dumps(valid_token_response()).encode(), "application/json")
        self.userinfo = (200, json.dumps(valid_user_info()).encode(), "application/json")
        self.requests = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def _reply(self, spec):
                status, body, ctype = spec
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                stub.requests.append(("POST", self.path))
                if self.path.startswith("/token"):
                    self._reply(stub.token)
                else:
                    self._reply((404, b"{}", "application/json"))

            def do_GET(self):
                stub.requests.append(("GET", self.path))
                if self.path.startswith("/userinfo"):
                    self._reply(stub.userinfo)
                else:
                    self._reply((404, b"{}", "application/json"))

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base(self):
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def set_token(self, body, status=200, content_type="application/json"):
        self.token = (status, _encode(body), content_type)

    def set_userinfo(self, body, status=200, content_type="application/json"):
        self.userinfo = (status, _encode(body), content_type)

    def calls(self, method, prefix):
        return [r for r in self.requests if r[0] == method and r[1].startswith(prefix)]


def _encode(body):
    if isinstance(body, bytes):
        return body
    if isinstance(body, str):
        return body.encode("utf-8")
    return json.dumps(body).encode("utf-8")
