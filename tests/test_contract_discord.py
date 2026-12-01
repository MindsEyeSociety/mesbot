"""Discord contract tests (FR-05, AC-04).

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
