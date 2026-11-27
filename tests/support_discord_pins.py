"""The discord.py API surface mesbot depends on (FR-05), pinned against the locked version.

``check_pins`` returns a list of violations (empty when every pin holds). The contract tests assert
it is empty for the installed discord.py; the self-tests in ``test_contract_discord.py`` change one
pinned thing at a time and assert it is reported (AC-04).
"""
import inspect
import re

LOCKED_VERSION = "2.3.2"  # must equal the discord.py pin in requirements.txt

P_ONLY = inspect.Parameter.POSITIONAL_ONLY
P_OR_K = inspect.Parameter.POSITIONAL_OR_KEYWORD
VAR_P = inspect.Parameter.VAR_POSITIONAL
K_ONLY = inspect.Parameter.KEYWORD_ONLY
VAR_K = inspect.Parameter.VAR_KEYWORD

# Attributes mesbot reads or methods it calls, by class path under the discord namespace.
ATTRIBUTES = {
    "Member": ["id", "name", "display_name", "mention", "roles", "guild", "guild_permissions",
               "send", "add_roles", "remove_roles"],
    "Guild": ["id", "name", "roles", "get_member", "fetch_member", "fetch_members", "get_channel",
              "fetch_channel", "fetch_ban", "ban", "unban", "bans"],
    "Role": ["id", "name"],
    "Message": ["author", "content", "guild", "channel", "channel_mentions", "reply", "edit"],
    "Client": ["user", "guilds", "fetch_guild", "get_guild", "fetch_user", "wait_until_ready",
               "setup_hook", "run", "dispatch"],
    "User": ["id", "name", "dm_channel", "send"],
    "DMChannel": ["fetch_message"],
    "TextChannel": ["id", "send"],
    "Permissions": ["administrator"],
    "BanEntry": ["user", "reason"],
    "Intents": ["members", "message_content", "guilds", "default"],
}

# (class, method) -> (kind, [(parameter, kind), ...]); kind is "coro", "sync" or "asyncgen".
# Every listed parameter must exist with that kind, and no other parameter may be required.
METHODS = {
    ("Member", "add_roles"): ("coro", [("roles", VAR_P)]),
    ("Member", "remove_roles"): ("coro", [("roles", VAR_P)]),
    ("Member", "send"): ("coro", [("content", P_OR_K)]),
    ("User", "send"): ("coro", [("content", P_OR_K)]),
    ("TextChannel", "send"): ("coro", [("content", P_OR_K)]),
    ("Message", "reply"): ("coro", [("content", P_OR_K)]),
    ("Message", "edit"): ("coro", [("content", K_ONLY)]),
    ("DMChannel", "fetch_message"): ("coro", [("id", P_ONLY)]),
    ("Guild", "fetch_member"): ("coro", [("member_id", P_ONLY)]),
    ("Guild", "fetch_channel"): ("coro", [("channel_id", P_ONLY)]),
    ("Guild", "get_member"): ("sync", [("user_id", P_ONLY)]),
    ("Guild", "get_channel"): ("sync", [("channel_id", P_ONLY)]),
    ("Guild", "fetch_members"): ("asyncgen", []),
    ("Guild", "bans"): ("asyncgen", []),
    ("Guild", "fetch_ban"): ("coro", [("user", P_OR_K)]),
    ("Guild", "ban"): ("coro", [("user", P_OR_K), ("reason", K_ONLY)]),
    ("Guild", "unban"): ("coro", [("user", P_OR_K), ("reason", K_ONLY)]),
    ("Client", "fetch_guild"): ("coro", [("guild_id", P_ONLY)]),
    ("Client", "fetch_user"): ("coro", [("user_id", P_ONLY)]),
    ("Client", "get_guild"): ("sync", [("id", P_ONLY)]),
    ("Client", "wait_until_ready"): ("coro", []),
    ("Client", "setup_hook"): ("coro", []),
    ("Client", "run"): ("sync", [("token", P_OR_K)]),
}

# Exception classes and their bases: the classes mesbot catches.
EXCEPTION_BASES = {
    "HTTPException": "DiscordException",
    "Forbidden": "HTTPException",
    "NotFound": "HTTPException",
    "DiscordServerError": "HTTPException",
}

# HTTP status -> the exception discord.py raises for it (checked in discord.http.HTTPClient.request).
STATUS_TO_EXCEPTION = {403: "Forbidden", 404: "NotFound"}
SERVER_ERROR_EXCEPTION = "DiscordServerError"  # raised for status >= 500

# Gateway event name -> (ConnectionState parser, argument it dispatches, mesbot handler).
EVENTS = {
    "message": ("parse_message_create", "message", "on_message"),
    "member_join": ("parse_guild_member_add", "member", "on_member_join"),
    "guild_remove": ("parse_guild_delete", "guild", "on_guild_remove"),
    "guild_join": ("parse_guild_create", "guild", "on_guild_join"),
}

# Discord API error codes mesbot branches on (format_dm_failure_message).
DM_BLOCKED_CODES = (50007, 50278)


def _lookup(ns, class_name):
    return getattr(ns, class_name, None)


def check_attributes(ns):
    out = []
    for cls_name, attrs in ATTRIBUTES.items():
        cls = _lookup(ns, cls_name)
        if cls is None:
            out.append(f"discord.{cls_name} is missing")
            continue
        for a in attrs:
            if not hasattr(cls, a):
                out.append(f"discord.{cls_name}.{a} is missing")
    obj = getattr(ns, "Object", None)
    try:
        if obj is None or obj(id=123).id != 123:
            out.append("discord.Object(id=...) no longer exposes .id")
    except Exception as e:
        out.append(f"discord.Object(id=...) no longer constructs: {e!r}")
    return out


def check_methods(ns):
    out = []
    for (cls_name, meth), (kind, params) in METHODS.items():
        cls = _lookup(ns, cls_name)
        fn = getattr(cls, meth, None) if cls is not None else None
        if fn is None:
            out.append(f"discord.{cls_name}.{meth} is missing")
            continue
        is_coro = inspect.iscoroutinefunction(fn)
        is_agen = inspect.isasyncgenfunction(fn)
        actual = "coro" if is_coro else "asyncgen" if is_agen else "sync"
        if actual != kind:
            out.append(f"discord.{cls_name}.{meth} is {actual}, expected {kind}")
        sig = inspect.signature(fn)
        actual_params = {n: p for n, p in sig.parameters.items() if n != "self"}
        for name, pkind in params:
            p = actual_params.get(name)
            if p is None:
                out.append(f"discord.{cls_name}.{meth} lost parameter {name}")
            elif p.kind != pkind:
                out.append(f"discord.{cls_name}.{meth} parameter {name} is {p.kind.name}, expected {pkind.name}")
        pinned = {n for n, _ in params}
        for n, p in actual_params.items():
            required = p.default is inspect.Parameter.empty and p.kind not in (VAR_P, VAR_K)
            if required and n not in pinned:
                out.append(f"discord.{cls_name}.{meth} gained required parameter {n}")
    return out


def check_exceptions(ns):
    out = []
    for name, base in EXCEPTION_BASES.items():
        cls = getattr(ns, name, None)
        base_cls = getattr(ns, base, None)
        if cls is None or base_cls is None:
            out.append(f"discord.{name} or discord.{base} is missing")
        elif not (isinstance(cls, type) and issubclass(cls, base_cls)):
            out.append(f"discord.{name} is no longer a subclass of discord.{base}")
    errors = getattr(ns, "errors", None)
    for name in ("Forbidden", "NotFound", "HTTPException"):
        if errors is not None and getattr(errors, name, None) is not getattr(ns, name, None):
            out.append(f"discord.errors.{name} is not discord.{name}")
    http_exc = getattr(ns, "HTTPException", None)
    if http_exc is not None:
        try:
            class _Resp:
                status = 403
                reason = "Forbidden"
            exc = http_exc(_Resp(), {"code": 50007, "message": "Cannot send messages to this user"})
            if getattr(exc, "code", None) != 50007:
                out.append("HTTPException no longer exposes .code from the API error body")
            if getattr(exc, "status", None) != 403:
                out.append("HTTPException no longer exposes .status")
        except Exception as e:  # constructor changed
            out.append(f"HTTPException(response, message) no longer constructs: {e!r}")
    return out


def check_status_codes(http_request_source):
    """Check the source of ``HTTPClient.request`` still maps the statuses mesbot branches on."""
    out = []
    flat = re.sub(r"\s+", " ", http_request_source)
    for status, exc in STATUS_TO_EXCEPTION.items():
        if not re.search(rf"status == {status}: (?:#[^\n]*)?\s*raise {exc}\(", flat):
            out.append(f"HTTP {status} is no longer raised as {exc}")
    if not re.search(rf"status >= 500: raise {SERVER_ERROR_EXCEPTION}\(", flat):
        out.append(f"HTTP >=500 is no longer raised as {SERVER_ERROR_EXCEPTION}")
    return out


def check_events(parser_sources):
    """``parser_sources`` maps parser name -> source text of the ConnectionState method."""
    out = []
    for event, (parser, arg, _handler) in EVENTS.items():
        src = re.sub(r"\s+", " ", parser_sources.get(parser, ""))
        if not re.search(rf"dispatch\(\s*['\"]{event}['\"]\s*,\s*{arg}\b", src):
            out.append(f"{parser} no longer dispatches '{event}' with {arg}")
    return out


def installed_http_source(ns):
    return inspect.getsource(ns.http.HTTPClient.request)


def installed_parser_sources(ns):
    state = ns.state.ConnectionState
    out = {}
    for _event, (parser, _arg, _h) in EVENTS.items():
        fn = getattr(state, parser, None)
        out[parser] = inspect.getsource(fn) if fn is not None else ""
    return out


def check_pins(ns, http_source=None, parser_sources=None):
    if http_source is None:
        http_source = installed_http_source(ns)
    if parser_sources is None:
        parser_sources = installed_parser_sources(ns)
    return (check_attributes(ns) + check_methods(ns) + check_exceptions(ns)
            + check_status_codes(http_source) + check_events(parser_sources))
