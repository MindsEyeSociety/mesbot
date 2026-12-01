"""Weekly fuzz harness for mesbot's handlers of outside input (FR-16, FR-17, FR-18, A-001).

Run it as a script (this is what the scheduled fuzz job does)::

    python tests/fuzz_harness.py --target all --seconds 600 --artifact-dir fuzz-artifacts

Three targets, each fuzzed for ``--seconds`` seconds with a seeded mutation fuzzer built on the
standard library (no new dependency, no network, no secrets):

* ``oauth_params``  - the ``state``, ``code`` and ``error`` query parameters of
  ``/oauth/callback`` and ``/oauth/authorize`` (raw bytes, percent-encoded).
* ``portal_json``   - the portal's token and user-info responses (status and body bytes) as
  ``oauth_callback`` handles them, including the ``membershipExpiration`` date parse.
* ``command_text``  - the command text ``on_message`` parses for ``!auth``, ``!id``, ``!role``,
  ``!setlog``, ``!setver``, ``!setevent`` and ``!clearevent``.

A target passes when no input makes the handler raise. The first crashing input of a target is
written to ``<artifact-dir>/<target>-<hash>.json`` (inputs are synthetic; nothing real is used)
and the process exits 1 after all targets have run. ``--inject-crash`` seeds a known-crashing
input (the self-test for FR-18). Fixed crashes are kept as regression cases in
``tests/fuzz_regression/*.json``, replayed by the regular unit suite.
"""
import argparse
import asyncio
import contextlib
import datetime as _datetime
import hashlib
import json
import logging
import os
import random
import sys
import time
import traceback
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import quote_from_bytes

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import mysql.connector  # noqa: E402

if not isinstance(mysql.connector.connect, MagicMock):
    # Importing main/server opens a MySQL connection; never let a fuzz run reach a database.
    mysql.connector._mesbot_real_connect = mysql.connector.connect
    mysql.connector.connect = MagicMock(name="connect")

if not hasattr(_datetime, "UTC"):
    _datetime.UTC = _datetime.timezone.utc

import discord  # noqa: E402
import requests  # noqa: E402

import main  # noqa: E402
import server  # noqa: E402

SEEDED_CRASH_KEY = "__seeded_crash__"
REGRESSION_DIR = Path(__file__).resolve().parent / "fuzz_regression"


# ------------------------------------------------------------------------------ shared helpers

class FuzzCursor:
    """Recording cursor: ``fetchone`` returns a row when the scenario says one exists."""

    def __init__(self, scenario):
        self._scenario = scenario
        self._last = ""
        self.rowcount = 0

    def execute(self, sql, params=None):
        self._last = sql

    def fetchone(self):
        if not self._scenario.get("row", True):
            return None
        return (5, 111)

    def fetchall(self):
        return []

    def close(self):
        pass


def make_response(status, body):
    response = requests.Response()
    response.status_code = status
    response._content = body
    response.encoding = "utf-8"
    response.headers["Content-Type"] = "application/json"
    return response


def _hex(b):
    return b.hex()


def _unhex(h):
    return bytes.fromhex(h) if h is not None else None


_INTERESTING_BYTES = [
    b"", b"a", b"0", b"-1", b"11111111-2222-3333-4444-555555555555", b"\xff\xfe\xfd", b"%00", b"%",
    b"A" * 5000, b"../../etc/passwd", b"\r\nX-Injected: 1", b"' OR 1=1 --", b"<script>alert(1)</script>",
    "état".encode(), "‮".encode(), "😀".encode(), b"\x00", b" ", b"&code=x&state=y", b"=",
    b"99999999999999999999999999", b"{}", b"null",
]


def mutate_bytes(rng, data):
    data = bytearray(data)
    for _ in range(rng.randint(1, 4)):
        op = rng.randint(0, 5)
        if op == 0 and data:
            data[rng.randrange(len(data))] = rng.randrange(256)
        elif op == 1:
            data[rng.randint(0, len(data)):0] = bytes(rng.randrange(256) for _ in range(rng.randint(1, 8)))
        elif op == 2 and data:
            start = rng.randrange(len(data))
            del data[start:start + rng.randint(1, 8)]
        elif op == 3 and data:
            start = rng.randrange(len(data))
            chunk = data[start:start + rng.randint(1, 16)]
            data[start:start] = chunk * rng.randint(1, 20)
        elif op == 4:
            data[rng.randint(0, len(data)):0] = rng.choice(_INTERESTING_BYTES)
        else:
            data = bytearray(rng.choice(_INTERESTING_BYTES))
    return bytes(data[:20000])


_INTERESTING_TEXT = [
    "", " ", "  ", "0", "-1", "-0", "٣", "²", "１２３", "123abc", "9" * 25, str(2**63), str(2**64 + 1),
    "<@123>", "<@!123>", "<#77>", "<#77> <#78>", "#chan", "@everyone", "‮", "\x00", "𝐕erified",
    "Verified", "Event Role", "111", "222", "Ｖerified", "\n", "\t", "a\nb", "x" * 3000, "😀", "É",
]


def mutate_text(rng, text):
    chars = list(text)
    for _ in range(rng.randint(1, 3)):
        op = rng.randint(0, 4)
        if op == 0 and chars:
            ch = chr(rng.choice([rng.randint(0, 0x7f), rng.randint(0x80, 0xffff)]))
            chars[rng.randrange(len(chars))] = "?" if 0xD800 <= ord(ch) <= 0xDFFF else ch
        elif op == 1:
            chars[rng.randint(0, len(chars)):0] = list(rng.choice(_INTERESTING_TEXT))
        elif op == 2 and chars:
            start = rng.randrange(len(chars))
            del chars[start:start + rng.randint(1, 6)]
        elif op == 3 and chars:
            start = rng.randrange(len(chars))
            chars[start:start] = chars[start:start + rng.randint(1, 8)] * rng.randint(1, 10)
        else:
            chars += list(" " + rng.choice(_INTERESTING_TEXT))
    return "".join(chars)[:5000]


# --------------------------------------------------------------------------------- the targets

class Target:
    name = ""
    seeds = []

    def setup(self, stack):
        raise NotImplementedError

    def generate(self, rng, corpus):
        raise NotImplementedError

    def run(self, data):
        raise NotImplementedError

    def seeded_crash(self):
        data = dict(self.seeds[0])
        data[SEEDED_CRASH_KEY] = True
        return data


def _server_patches(stack, scenario):
    stack.enter_context(patch.dict(os.environ, {
        "TOKEN_URL": "http://portal.invalid/token", "USER_API_URL": "http://portal.invalid/userinfo",
        "AUTHORIZE_URL": "http://portal.invalid/authorize", "CLIENT_ID": "fuzz-client",
        "CLIENT_SECRET": "fuzz-secret", "REDIRECT_URI": "http://localhost/oauth/callback"}))
    stack.enter_context(patch.object(server.requests, "post", lambda url, data=None, **kw: scenario["token"]))
    stack.enter_context(patch.object(server.requests, "get", lambda url, headers=None, **kw: scenario["info"]))
    stack.enter_context(patch.object(server, "get_cursor", lambda: FuzzCursor(scenario)))
    stack.enter_context(patch.object(server.time, "sleep", lambda *_: None))
    stack.enter_context(patch.object(server, "cnx", MagicMock(name="cnx"), create=True))
    stack.enter_context(patch.dict(server.app.config, {"TESTING": True, "PROPAGATE_EXCEPTIONS": True}))


def _valid_user_info(days=365):
    return {"membershipType": "Full", "membershipNumber": "US0000000001",
            "membershipExpiration": (_datetime.date.today() + _datetime.timedelta(days=days)).isoformat()}


class OAuthParamsTarget(Target):
    name = "oauth_params"
    seeds = [
        {"path": "callback", "state": _hex(b"11111111-2222-3333-4444-555555555555"), "code": _hex(b"abc"),
         "error": None, "state_found": True},
        {"path": "callback", "state": None, "code": None, "error": _hex(b"access_denied"), "state_found": False},
        {"path": "callback", "state": _hex(b"s"), "code": _hex(b"c"), "error": _hex(b"access_denied"), "state_found": True},
        {"path": "authorize", "state": _hex(b"11111111-2222-3333-4444-555555555555"), "code": None, "error": None,
         "state_found": False},
        {"path": "authorize", "state": None, "code": None, "error": None, "state_found": False},
    ]

    def setup(self, stack):
        self.scenario = {
            "token": make_response(200, json.dumps({"access_token": "t"}).encode()),
            "info": make_response(200, json.dumps(_valid_user_info()).encode()),
            "row": True,
        }
        _server_patches(stack, self.scenario)
        self.client = server.app.test_client()

    def generate(self, rng, corpus):
        data = dict(rng.choice(corpus))
        for key in ("state", "code", "error"):
            roll = rng.random()
            if roll < 0.25:
                data[key] = mutate_hex(rng, data.get(key))
            elif roll < 0.35:
                data[key] = None
            elif roll < 0.45:
                data[key] = _hex(rng.choice(_INTERESTING_BYTES))
        if rng.random() < 0.2:
            data["path"] = rng.choice(["callback", "authorize"])
        if rng.random() < 0.3:
            data["state_found"] = rng.random() < 0.7
        return data

    def run(self, data):
        self.scenario["row"] = bool(data.get("state_found", True))
        pairs = []
        for key in ("state", "code", "error"):
            raw = _unhex(data.get(key))
            if raw is not None:
                pairs.append(f"{key}={quote_from_bytes(raw)}")
        query = "&".join(pairs)
        self.client.get(f"/oauth/{data['path']}?{query}")


def mutate_hex(rng, hexed):
    base = _unhex(hexed) if hexed is not None else b""
    return _hex(mutate_bytes(rng, base))


class PortalJsonTarget(Target):
    name = "portal_json"
    seeds = [
        {"token_status": 200, "token_body": _hex(json.dumps({"access_token": "t"}).encode()),
         "info_status": 200, "info_body": _hex(json.dumps(_valid_user_info()).encode())},
        {"token_status": 200, "token_body": _hex(b"[]"), "info_status": 200, "info_body": _hex(b"{}")},
        {"token_status": 200, "token_body": _hex(json.dumps({"access_token": "t"}).encode()),
         "info_status": 200, "info_body": _hex(json.dumps(
             {"membershipType": "Full", "membershipNumber": "US1", "membershipExpiration": "2099-02-30"}).encode())},
    ]
    _DATES = ["2099-12-31", "2026-02-30", "2099-12-31T00:00:00", "", "0000-00-00", "9999-12-31", "2000-01-01",
              "31/12/2099", "2099-1-1", " 2099-12-31", "2099-12-31 ", "١٤٤٧-٠١-٠١", "2099-13-01", "-1"]
    _TYPES = ["Full", "Trial", "Monthly", "None", "", None, 0, 7, ["Full"], {"a": 1}, True, "Full\x00"]

    def setup(self, stack):
        self.scenario = {"token": None, "info": None, "row": True}
        _server_patches(stack, self.scenario)
        self.client = server.app.test_client()

    def generate(self, rng, corpus):
        data = dict(rng.choice(corpus))
        roll = rng.random()
        if roll < 0.3:
            data["info_body"] = _hex(self._structured_info(rng))
        elif roll < 0.5:
            data["token_body"] = _hex(self._structured_token(rng))
        elif roll < 0.75:
            key = rng.choice(["token_body", "info_body"])
            data[key] = mutate_hex(rng, data[key])
        else:
            key = rng.choice(["token_status", "info_status"])
            data[key] = rng.choice([200, 200, 200, 201, 204, 301, 400, 401, 403, 404, 429, 500, 502, 503, 599])
        return data

    def _structured_info(self, rng):
        info = _valid_user_info()
        for key in list(info):
            roll = rng.random()
            if roll < 0.15:
                del info[key]
            elif roll < 0.3:
                info[key] = rng.choice([None, 0, 1.5, True, [], {}, "", "x" * 500, ["a"], {"a": "b"}])
        if rng.random() < 0.6:
            info["membershipExpiration"] = rng.choice(self._DATES)
        if rng.random() < 0.4:
            info["membershipType"] = rng.choice(self._TYPES)
        if rng.random() < 0.2:
            info["extra"] = {"nested": [1, 2, {"a": None}]}
        shape = rng.random()
        if shape < 0.1:
            return json.dumps([info]).encode()
        if shape < 0.15:
            return json.dumps("membershipType").encode()
        return json.dumps(info).encode()

    def _structured_token(self, rng):
        value = rng.choice([None, 0, 12345, True, [], {}, "", "tok", "t" * 4000, ["a"], "tok\x00", 1.5])
        body = rng.choice([{"access_token": value}, {"token": "x"}, {}, [value], value])
        return json.dumps(body).encode()

    def run(self, data):
        # A body is either raw bytes (hex) or, for readable regression cases, a JSON value.
        def body(prefix):
            if f"{prefix}_body" in data:
                return _unhex(data[f"{prefix}_body"])
            return json.dumps(data[f"{prefix}_json"]).encode()

        self.scenario["token"] = make_response(data["token_status"], body("token"))
        self.scenario["info"] = make_response(data["info_status"], body("info"))
        self.client.get("/oauth/callback?state=11111111-2222-3333-4444-555555555555&code=abc")


class CommandTextTarget(Target):
    name = "command_text"
    _COMMANDS = ["!auth", "!id", "!role", "!setlog", "!setver", "!setevent", "!clearevent", "!help", "!expire"]
    seeds = [
        {"content": c, "dm": dm, "admin": admin, "mentions": mentions, "row": True}
        for c, dm, admin, mentions in [
            ("!auth", False, False, []), ("!auth", True, False, []), ("!auth Modern Enigma Society", True, False, []),
            ("!auth 123456789012345678", True, False, []), ("!id", False, False, []), ("!id 42", False, False, []),
            ("!id abc", False, False, []), ("!role", False, True, []), ("!role Verified", False, True, []),
            ("!role 111", False, True, []), ("!setlog", False, True, []), ("!setlog <#77>", False, True, [77]),
            ("!setver <#77>", False, True, [77]), ("!setver", False, True, []), ("!setevent", False, True, []),
            ("!setevent 12 Event Role", False, True, []), ("!setevent x Event Role", False, True, []),
            ("!clearevent", False, True, []), ("!role Verified", False, False, []), ("!expire", False, False, []),
        ]
    ]

    def setup(self, stack):
        self.scenario = {"row": True}
        stack.enter_context(patch.object(main, "get_cursor", lambda: FuzzCursor(self.scenario)))
        stack.enter_context(patch.object(main, "cnx", MagicMock(name="cnx"), create=True))
        self.loop = asyncio.new_event_loop()
        stack.callback(self.loop.close)

    def generate(self, rng, corpus):
        data = dict(rng.choice(corpus))
        roll = rng.random()
        if roll < 0.6:
            data["content"] = mutate_text(rng, data["content"])
        elif roll < 0.75:
            data["content"] = rng.choice(self._COMMANDS) + rng.choice(["", " ", "  "]) + rng.choice(_INTERESTING_TEXT)
        elif roll < 0.85:
            data["mentions"] = [rng.choice([0, 77, 2**63, 2**64, -1, 10**30]) for _ in range(rng.randint(0, 3))]
        else:
            data["dm"] = rng.random() < 0.4
            data["admin"] = rng.random() < 0.6
            data["row"] = rng.random() < 0.6
        return data

    def run(self, data):
        self.scenario["row"] = bool(data.get("row", True))
        self.loop.run_until_complete(self._call(data))

    async def _call(self, data):
        known_guild = MagicMock(spec=discord.Guild, name="known_guild")
        known_guild.id = 9
        known_guild.name = "Modern Enigma Society"
        known_guild.roles = [self._role(111, "Verified"), self._role(222, "Event Role")]
        known_guild.fetch_member = AsyncMock(return_value=MagicMock(spec=discord.Member))

        async def fetch_guild(guild_id):
            if guild_id == 9:
                return known_guild
            response = MagicMock()
            response.status = 404
            response.reason = "Not Found"
            raise discord.NotFound(response, {"code": 10004, "message": "Unknown Guild"})

        client = MagicMock(name="client")
        client.user.id = 1
        client.guilds = [known_guild]
        client.fetch_guild = fetch_guild
        client.on_member_join = AsyncMock()
        client.log_message = AsyncMock()

        message = MagicMock(name="message")
        message.content = data["content"]
        message.reply = AsyncMock()
        if data.get("dm"):
            message.author = MagicMock(spec=discord.User)
            message.author.id = 3
            message.guild = None
            message.channel = MagicMock(spec=discord.DMChannel)
        else:
            message.author = MagicMock(spec=discord.Member)
            message.author.id = 3
            message.author.guild_permissions.administrator = bool(data.get("admin"))
            message.guild = known_guild
            message.channel = MagicMock(spec=discord.TextChannel)
            message.channel.id = 77
        mentions = []
        for channel_id in data.get("mentions") or []:
            mention = MagicMock()
            mention.id = channel_id
            mentions.append(mention)
        message.channel_mentions = mentions
        await main.MyClient.on_message(client, message)

    @staticmethod
    def _role(role_id, name):
        role = MagicMock(spec=discord.Role)
        role.id = role_id
        role.name = name
        return role


TARGETS = {t.name: t for t in (OAuthParamsTarget(), PortalJsonTarget(), CommandTextTarget())}


# ----------------------------------------------------------------------------- the fuzz engine

def input_hash(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:12]


def write_artifact(artifact_dir, target_name, data, tb):
    artifact_dir = Path(artifact_dir)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    path = artifact_dir / f"{target_name}-{input_hash(data)}.json"
    path.write_text(json.dumps({"target": target_name, "input": data, "traceback": tb},
                               indent=2, sort_keys=True, default=str), encoding="utf-8")
    return path


def _guarded_run(target, data):
    if data.get(SEEDED_CRASH_KEY):
        raise RuntimeError("seeded crash (fuzz self-test)")
    target.run(data)


def run_target(target, seconds, seed=0, artifact_dir="fuzz-artifacts", inject_crash=False,
               max_inputs=None, log=print):
    """Fuzz one target. Returns None when it passed, else the path of the crash artifact."""
    rng = random.Random(f"{seed}:{target.name}")
    corpus = [dict(s) for s in target.seeds]
    queue = list(corpus)
    if inject_crash:
        queue.insert(0, target.seeded_crash())
    deadline = time.monotonic() + seconds
    executed = 0
    previous_disable = logging.root.manager.disable
    logging.disable(logging.CRITICAL)  # the handlers log state tokens at DEBUG; keep CI logs clean
    try:
        with contextlib.ExitStack() as stack:
            target.setup(stack)
            while True:
                if queue:
                    data = queue.pop(0)
                else:
                    if time.monotonic() >= deadline or (max_inputs is not None and executed >= max_inputs):
                        break
                    data = target.generate(rng, corpus)
                executed += 1
                try:
                    _guarded_run(target, data)
                except Exception:
                    tb = traceback.format_exc()
                    path = write_artifact(artifact_dir, target.name, data, tb)
                    log(f"[fuzz] {target.name}: CRASH after {executed} inputs; input saved to {path}\n{tb}")
                    return path
    finally:
        logging.disable(previous_disable)
    log(f"[fuzz] {target.name}: {executed} inputs, no crash")
    return None


def replay(path):
    """Run one saved input (a crash artifact) once; raises if it still crashes."""
    replay_case(json.loads(Path(path).read_text(encoding="utf-8")))


def replay_case(case):
    """Run one ``{"target": ..., "input": {...}}`` case once; raises if it crashes."""
    target = TARGETS[case["target"]]
    previous_disable = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with contextlib.ExitStack() as stack:
            target.setup(stack)
            target.run(case["input"])
    finally:
        logging.disable(previous_disable)


def main_cli(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target", default="all", help="oauth_params, portal_json, command_text or all")
    parser.add_argument("--seconds", type=float, default=600, help="fuzzing time per target")
    parser.add_argument("--seed", default="0")
    parser.add_argument("--artifact-dir", default="fuzz-artifacts")
    parser.add_argument("--max-inputs", type=int, default=None, help="stop a target after N generated inputs")
    parser.add_argument("--inject-crash", action="store_true", help="self-test: seed a crashing input")
    args = parser.parse_args(argv)
    names = list(TARGETS) if args.target == "all" else [args.target]
    unknown = [n for n in names if n not in TARGETS]
    if unknown:
        parser.error(f"unknown target(s): {unknown}")
    crashes = []
    for name in names:
        result = run_target(TARGETS[name], args.seconds, args.seed, args.artifact_dir,
                            args.inject_crash, args.max_inputs)
        if result:
            crashes.append(str(result))
    if crashes:
        print(f"[fuzz] FAILED: {len(crashes)} target(s) crashed: {crashes}")
        return 1
    print("[fuzz] all targets passed")
    return 0


if __name__ == "__main__":
    sys.exit(main_cli())
