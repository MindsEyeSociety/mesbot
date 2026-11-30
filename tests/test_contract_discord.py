"""Discord contract tests (FR-05, AC-04).

<<<<<<< HEAD
These pin the discord.py API mesbot uses against the locked version, with no network. The
self-tests change one pinned thing at a time (a missing attribute, a changed signature, a changed
exception class, a changed status mapping) and show the pins notice it.
"""
import ast
import re
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import discord

import main
import support_discord_pins as pins

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parent.parent


def fresh_namespace():
    """A throwaway copy of the discord namespace that a self-test can change freely."""
    ns = types.ModuleType("discord_copy")
    ns.__dict__.update(vars(discord))
    return ns


# --- the real contract --------------------------------------------------------------------------

def test_installed_discord_py_is_the_locked_version():
    assert discord.__version__ == pins.LOCKED_VERSION
    for lock in ("requirements.txt", "requirements.lock", "requirements-dev.lock"):
        text = (ROOT / lock).read_text(encoding="utf-8")
        assert re.search(r"discord\.py==" + re.escape(pins.LOCKED_VERSION) + r"\b", text), lock


def test_attributes_mesbot_reads_exist():
    assert pins.check_attributes(discord) == []


def test_method_signatures_mesbot_calls_hold():
    assert pins.check_methods(discord) == []


def test_exception_classes_and_error_body_fields_hold():
    assert pins.check_exceptions(discord) == []


def test_http_status_codes_mesbot_branches_on_are_mapped():
    assert pins.check_status_codes(pins.installed_http_source(discord)) == []


def test_gateway_events_dispatch_what_the_handlers_expect():
    assert pins.check_events(pins.installed_parser_sources(discord)) == []


def test_all_pins_hold():
    assert pins.check_pins(discord) == []


@pytest.mark.parametrize("event", list(pins.EVENTS))
def test_mesbot_handlers_take_the_dispatched_argument(event):
    import inspect
    _parser, arg, handler = pins.EVENTS[event]
    fn = getattr(main.MyClient, handler)
    assert inspect.iscoroutinefunction(fn)
    assert list(inspect.signature(fn).parameters) == ["self", arg]


def test_dm_blocked_codes_pinned_to_the_forbidden_exception():
    """format_dm_failure_message treats Forbidden 50007 and 50278 as blocked DMs."""
    for code in pins.DM_BLOCKED_CODES:
        resp = MagicMock(status=403, reason="Forbidden")
        err = discord.Forbidden(resp, {"code": code, "message": "x"})
        assert err.code == code
        assert "privacy settings block DMs" in main.format_dm_failure_message("Sam", 1, "the link", err)


def test_member_is_what_on_message_isinstance_checks_against():
    assert isinstance(MagicMock(spec=discord.Member), discord.Member)
    assert not isinstance(MagicMock(spec=discord.User), discord.Member)


def test_tasks_loop_api_used_by_the_client():
    from discord.ext import tasks
    loop = main.MyClient.check_user_states
    assert isinstance(loop, tasks.Loop)
    for attr in ("start", "is_running", "before_loop"):
        assert hasattr(loop, attr)


def test_mesbot_only_uses_discord_attributes_that_are_pinned():
    """Every ``discord.X`` name main.py references at module level is present in this version."""
    tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
    names = {n.attr for n in ast.walk(tree)
             if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "discord"}
    missing = sorted(a for a in names if not hasattr(discord, a))
    assert not missing, missing


def test_every_discord_exception_mesbot_catches_is_pinned():
    tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
    caught = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ExceptHandler) and n.type is not None:
            for t in ast.walk(n.type):
                if (isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
                        and t.value.id == "discord" and t.attr != "errors"):
                    caught.add(t.attr)
                if (isinstance(t, ast.Attribute) and isinstance(t.value, ast.Attribute)
                        and t.value.attr == "errors"):
                    caught.add(t.attr)
    assert caught, "expected main.py to catch discord exceptions"
    pinned = set(pins.EXCEPTION_BASES)
    assert caught <= pinned, f"caught but not pinned: {sorted(caught - pinned)}"


# --- AC-04 self-tests: change one pinned thing, a pin fails -------------------------------------

def test_selftest_a_removed_method_is_detected(monkeypatch):
    monkeypatch.delattr(discord.Member, "add_roles")
    assert any("add_roles" in v for v in pins.check_pins(discord))


def test_selftest_a_removed_attribute_is_detected(monkeypatch):
    ns = fresh_namespace()
    ns.Message = type("Message", (), {})  # a Message with none of the attributes
    assert any("Message" in v for v in pins.check_attributes(ns))


def test_selftest_a_new_required_parameter_is_detected(monkeypatch):
    async def fetch_member(self, member_id, /, extra):
        pass
    monkeypatch.setattr(discord.Guild, "fetch_member", fetch_member)
    assert any("gained required parameter extra" in v for v in pins.check_methods(discord))


def test_selftest_a_parameter_kind_change_is_detected(monkeypatch):
    async def fetch_member(self, *, member_id):
        pass
    monkeypatch.setattr(discord.Guild, "fetch_member", fetch_member)
    assert any("member_id" in v for v in pins.check_methods(discord))


def test_selftest_sync_becoming_async_is_detected(monkeypatch):
    async def get_member(self, user_id, /):
        pass
    monkeypatch.setattr(discord.Guild, "get_member", get_member)
    assert any("get_member" in v for v in pins.check_methods(discord))


def test_selftest_async_iterator_becoming_a_coroutine_is_detected(monkeypatch):
    async def bans(self):
        return []
    monkeypatch.setattr(discord.Guild, "bans", bans)
    assert any("bans" in v for v in pins.check_methods(discord))


def test_selftest_changed_exception_hierarchy_is_detected():
    ns = fresh_namespace()
    ns.Forbidden = type("Forbidden", (Exception,), {})
    assert any("Forbidden" in v for v in pins.check_exceptions(ns))


def test_selftest_error_body_code_no_longer_exposed_is_detected():
    ns = fresh_namespace()

    class NoCode(discord.HTTPException):
        def __init__(self, response, message):
            super().__init__(response, message)
            del self.code
    ns.HTTPException = NoCode
    ns.Forbidden = type("Forbidden", (NoCode,), {})
    assert any("code" in v for v in pins.check_exceptions(ns))


@pytest.mark.parametrize("status,exc", [(403, "Forbidden"), (404, "NotFound")])
def test_selftest_changed_status_mapping_is_detected(status, exc):
    src = pins.installed_http_source(discord)
    mutated = src.replace(f"status == {status}", f"status == {status + 1}")
    assert mutated != src
    assert any(f"HTTP {status}" in v for v in pins.check_status_codes(mutated))


def test_selftest_changed_server_error_mapping_is_detected():
    src = pins.installed_http_source(discord)
    mutated = src.replace("status >= 500", "status >= 600")
    assert any(">=500" in v for v in pins.check_status_codes(mutated))


def test_selftest_changed_event_name_is_detected():
    sources = pins.installed_parser_sources(discord)
    sources["parse_guild_member_add"] = sources["parse_guild_member_add"].replace("'member_join'", "'member_added'")
    assert any("member_join" in v for v in pins.check_events(sources))
=======
Pins the discord.py surface mesbot uses against the locked version, with no network access: the
checks only inspect the installed library. ``tests/contracts/discord_pins.json`` is the pin list;
``tests/discord_pin_check.py`` evaluates it. The self-tests change one pinned thing at a time in
the library under test and show the contract tests then fail (AC-04).
"""
import copy
import inspect
import re
from pathlib import Path

import discord
import discord.ext.tasks
import pytest

import discord_pin_check as dpc
import main

PINS = dpc.load_pins()
ROOT = Path(__file__).resolve().parent.parent


def test_installed_discord_py_is_the_pinned_version():
    assert discord.__version__ == PINS["discord_py_version"]


def test_lock_files_pin_the_same_discord_py_version():
    for lock in ("requirements.lock", "requirements-dev.lock"):
        text = (ROOT / lock).read_text(encoding="utf-8")
        m = re.search(r"^discord\.py==([\w.]+)", text, re.M)
        assert m, f"{lock} does not pin discord.py"
        assert m.group(1) == PINS["discord_py_version"], f"{lock} pins {m.group(1)}"


def test_every_pinned_discord_api_is_present_and_compatible():
    assert dpc.check_pins(PINS, discord) == []


def test_mesbot_event_handlers_have_the_signatures_discord_py_calls_them_with():
    assert dpc.check_handlers(PINS, main.MyClient) == []


def test_mesbot_client_is_a_discord_client_with_the_pinned_intents_api():
    assert issubclass(main.MyClient, discord.Client)
    intents = discord.Intents.default()
    intents.members = True
    intents.message_content = True
    intents.guilds = True
    assert intents.members and intents.message_content and intents.guilds


def test_forbidden_and_not_found_carry_the_discord_error_code_mesbot_reads():
    response = type("R", (), {"status": 403, "reason": "Forbidden"})()
    err = discord.Forbidden(response, {"code": 50007, "message": "Cannot send messages to this user"})
    assert err.code == 50007 and err.status == 403
    assert isinstance(err, discord.HTTPException)
    gone = discord.NotFound(type("R", (), {"status": 404, "reason": "Not Found"})(), "unknown")
    assert gone.status == 404 and isinstance(gone, discord.HTTPException)


def test_discord_object_and_utils_get_behave_as_mesbot_uses_them():
    assert discord.Object(id=5).id == 5
    items = [type("R", (), {"id": 1, "name": "a"})(), type("R", (), {"id": 2, "name": "b"})()]
    assert discord.utils.get(items, id=2).name == "b"
    assert discord.utils.get(items, name="zzz") is None


def test_every_discord_attribute_main_py_uses_is_covered_by_a_pin():
    """The pin list can't silently fall behind the code: each ``discord.X`` name main.py uses
    must be pinned (as a class, exception, function or alias)."""
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    used = set(re.findall(r"(?<![/\w.])discord\.(?:errors\.)?([A-Z][A-Za-z]+|utils|ext)\b", source))
    pinned = (set(PINS["classes"]) | set(PINS["exceptions"]) | {"utils", "ext", "errors"}
              | {c.split(".")[0] for c in PINS["classes"]})
    # DiscordException types and Client are pinned; Member/DMChannel/Object/Intents likewise.
    unpinned = sorted(used - pinned)
    assert unpinned == [], f"discord names used in main.py but not pinned: {unpinned}"


# --------------------------------------------------------------------- self-tests (AC-04)

def _real_signature_without(cls, name, drop):
    original = getattr(cls, name)
    params = [p for p in inspect.signature(original).parameters.values() if p.name != drop]

    async def replacement(*args, **kwargs):  # pragma: no cover - never awaited
        return None

    replacement.__signature__ = inspect.Signature(params)
    replacement.__name__ = name
    return replacement


def test_selftest_removed_attribute_is_detected():
    """An attribute mesbot reads that the library no longer has (simulated by pinning one
    that does not exist) is reported."""
    pins = copy.deepcopy(PINS)
    pins["classes"]["Role"]["attributes"].append("attribute_removed_in_a_future_discord_py")
    failures = dpc.check_pins(pins, discord)
    assert any("Role.attribute_removed_in_a_future_discord_py" in f for f in failures), failures


def test_selftest_a_property_removed_from_the_library_is_detected(monkeypatch):
    monkeypatch.delattr(discord.Member, "guild_permissions")
    failures = dpc.check_pins(PINS, discord)
    assert any("Member.guild_permissions" in f for f in failures), failures


def test_selftest_removed_method_is_detected(monkeypatch):
    monkeypatch.delattr(discord.Guild, "fetch_member")
    failures = dpc.check_pins(PINS, discord)
    assert any("Guild.fetch_member" in f for f in failures), failures


def test_selftest_changed_method_signature_is_detected(monkeypatch):
    monkeypatch.setattr(discord.Member, "add_roles", _real_signature_without(discord.Member, "add_roles", "roles"))
    failures = dpc.check_pins(PINS, discord)
    assert any("Member.add_roles" in f and "roles" in f for f in failures), failures


def test_selftest_method_no_longer_a_coroutine_is_detected(monkeypatch):
    monkeypatch.setattr(discord.Message, "reply", lambda self, content=None: None)
    failures = dpc.check_pins(PINS, discord)
    assert any("Message.reply" in f and "coroutine" in f for f in failures), failures


def test_selftest_changed_exception_hierarchy_is_detected(monkeypatch):
    monkeypatch.setattr(discord, "Forbidden", type("Forbidden", (Exception,), {}))
    failures = dpc.check_pins(PINS, discord)
    assert any("Forbidden" in f for f in failures), failures


def test_selftest_changed_http_status_mapping_is_detected():
    real = inspect.getsource

    def drifted(obj):
        return real(obj).replace("== 403", "== 401")

    failures = dpc.check_pins(PINS, discord, getsource=drifted)
    assert any("403" in f and "Forbidden" in f for f in failures), failures


def test_selftest_renamed_gateway_event_is_detected():
    real = inspect.getsource

    def drifted(obj):
        return real(obj).replace("'guild_remove'", "'guild_removed'").replace('"guild_remove"', '"guild_removed"')

    failures = dpc.check_pins(PINS, discord, getsource=drifted)
    assert any("guild_remove" in f for f in failures), failures


def test_selftest_changed_handler_signature_is_detected():
    class Drifted:
        async def on_message(self, msg):  # renamed parameter
            return None

    failures = dpc.check_handlers(PINS, Drifted)
    assert any("on_message" in f for f in failures), failures


def test_selftest_pin_for_a_missing_class_is_detected():
    pins = copy.deepcopy(PINS)
    pins["classes"]["NoSuchDiscordClass"] = {"attributes": [], "methods": {}}
    assert any("NoSuchDiscordClass" in f for f in dpc.check_pins(pins, discord))
>>>>>>> 6856d03be7a08ade9c5786f43c86fa02265e4d15
