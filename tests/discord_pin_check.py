"""Checker for tests/contracts/discord_pins.json (FR-05).

``check_pins`` compares the pin list with a discord module and returns a list of failure
messages (empty when everything matches). It takes the module and a ``getsource`` callable as
arguments so the self-tests can show that each kind of drift (a removed attribute, a changed
signature, a re-parented exception class, a changed HTTP status branch) is caught.
"""
import functools
import inspect
import json
import re
from pathlib import Path
from unittest.mock import MagicMock

PINS_PATH = Path(__file__).resolve().parent / "contracts" / "discord_pins.json"


def load_pins():
    return json.loads(PINS_PATH.read_text(encoding="utf-8"))


def _resolve(module, dotted):
    return functools.reduce(getattr, dotted.split("."), module)


def _class_has_attribute(cls, name):
    if hasattr(cls, name):
        return True
    for klass in inspect.getmro(cls):
        if name in getattr(klass, "__annotations__", {}):
            return True
        slots = getattr(klass, "__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        if name in slots:
            return True
    return False


def _check_callable(label, obj, spec, failures):
    if not callable(obj):
        failures.append(f"{label}: not callable")
        return
    kind = spec["kind"]
    if kind == "async" and not inspect.iscoroutinefunction(obj):
        failures.append(f"{label}: expected a coroutine function")
    try:
        params = inspect.signature(obj).parameters
    except (TypeError, ValueError):
        failures.append(f"{label}: signature unavailable")
        return
    has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    for name in spec["params"]:
        if name not in params and not has_var_kw:
            failures.append(f"{label}: parameter '{name}' is gone (has {list(params)})")


def check_pins(pins, module, getsource=inspect.getsource):
    failures = []
    for dotted, spec in pins["classes"].items():
        try:
            cls = _resolve(module, dotted)
        except AttributeError:
            failures.append(f"{dotted}: class is gone")
            continue
        for attr in spec["attributes"]:
            if not _class_has_attribute(cls, attr):
                failures.append(f"{dotted}.{attr}: attribute is gone")
        for name, mspec in spec["methods"].items():
            member = getattr(cls, name, None)
            if member is None:
                failures.append(f"{dotted}.{name}: method is gone")
                continue
            _check_callable(f"{dotted}.{name}", member, mspec, failures)
    for dotted, spec in pins["functions"].items():
        try:
            fn = _resolve(module, dotted)
        except AttributeError:
            failures.append(f"{dotted}: function is gone")
            continue
        _check_callable(dotted, fn, spec, failures)

    for name, spec in pins["exceptions"].items():
        exc = getattr(module, name, None)
        if exc is None or not inspect.isclass(exc) or not issubclass(exc, BaseException):
            failures.append(f"discord.{name}: exception class is gone")
            continue
        base_names = [b.__name__ for b in inspect.getmro(exc)[1:]]
        for base in spec["bases"]:
            if base not in base_names:
                failures.append(f"discord.{name}: no longer derives from {base} (mro {base_names})")
    for alias, target in pins["aliases"].items():
        try:
            if _resolve(module, alias) is not getattr(module, target):
                failures.append(f"discord.{alias} is no longer discord.{target}")
        except AttributeError:
            failures.append(f"discord.{alias}: gone")

    # Instances: status and code attributes the handlers read.
    response = MagicMock()
    for name, spec in pins["exceptions"].items():
        exc_cls = getattr(module, name, None)
        if exc_cls is None or spec["status"] is None or not issubclass(exc_cls, getattr(module, "HTTPException", Exception)):
            continue
        response.status = spec["status"]
        response.reason = "reason"
        try:
            instance = exc_cls(response, {"code": 50007, "message": "m"})
        except Exception as exc:  # constructor signature changed
            failures.append(f"discord.{name}(response, message): constructor changed: {exc}")
            continue
        if getattr(instance, "status", None) != spec["status"]:
            failures.append(f"discord.{name}: .status no longer carries the response status")
        if getattr(instance, "code", None) != 50007:
            failures.append(f"discord.{name}: .code no longer carries the Discord error code")

    # HTTP status codes the library maps to the exception classes mesbot branches on.
    try:
        http_source = getsource(module.http.HTTPClient.request)
    except Exception as exc:
        failures.append(f"discord.http.HTTPClient.request: source unavailable: {exc}")
        http_source = ""
    for branch in pins["http_status_branches"]:
        op, number = branch["status"].split()
        op = re.escape(op)
        pattern = rf"status\s*{op}\s*{number}[\s\S]{{0,160}}?{branch['raises']}\("
        if not re.search(pattern, http_source):
            failures.append(f"HTTP status {branch['status']} no longer raises {branch['raises']}")

    try:
        state_source = getsource(module.state)
    except Exception as exc:
        failures.append(f"discord.state: source unavailable: {exc}")
        state_source = ""
    for event in pins["dispatched_events"]:
        if not re.search(rf"dispatch\(\s*['\"]{event}['\"]", state_source):
            failures.append(f"gateway event '{event}' is no longer dispatched")
    return failures


def check_handlers(pins, client_class):
    """The event handlers on mesbot's client keep the signatures discord.py calls them with."""
    failures = []
    for name, expected in pins["handlers"].items():
        fn = getattr(client_class, name, None)
        if fn is None or not inspect.iscoroutinefunction(fn):
            failures.append(f"{name}: handler missing or not a coroutine")
            continue
        got = list(inspect.signature(fn).parameters)
        if got != expected:
            failures.append(f"{name}: signature {got} != pinned {expected}")
    return failures
