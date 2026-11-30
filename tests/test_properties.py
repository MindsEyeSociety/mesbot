"""Property tests on mesbot's six pure decision and formatting functions (FR-15, AC-13).

Each property draws 1,000 seeded examples (``property_harness.EXAMPLES``) and states an
invariant of the function. They run in the unit-tests job with the rest of the suite.
"""
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock

import discord
import pytest

import main
import property_harness as ph
import server
from name_utils import format_member_name
from property_harness import prop

VALID_TYPES = {"Full", "Trial", "Monthly"}
SIX_TARGETS = {
    "format_member_name", "is_membership_type_valid", "is_membership_expired",
    "build_event_attendee_query", "format_dm_failure_message", "MyClient._classify_unauthorized",
}


# ================================================================== format_member_name

def _name_args(rng):
    return (ph.blank_or_text(rng), ph.blank_or_text(rng), ph.blank_or_text(rng))


def _strip(value):
    return (value or "").strip()


@prop("format_member_name", _name_args)
def name_is_always_a_trimmed_string(first, last, nickname):
    result = format_member_name(first, last, nickname)
    assert isinstance(result, str)
    assert result == result.strip()


@prop("format_member_name", _name_args)
def a_nickname_is_preferred_over_the_legal_first_name(first, last, nickname):
    result = format_member_name(first, last, nickname)
    if _strip(nickname):
        assert result.startswith(_strip(nickname))
        assert result == f"{_strip(nickname)} {_strip(last)}".strip()


@prop("format_member_name", _name_args)
def without_a_nickname_the_legal_first_name_is_used(first, last, nickname):
    result = format_member_name(first, last, nickname)
    if not _strip(nickname):
        assert result == f"{_strip(first)} {_strip(last)}".strip()


@prop("format_member_name", _name_args)
def the_surname_is_always_kept_and_all_blank_gives_empty(first, last, nickname):
    result = format_member_name(first, last, nickname)
    if _strip(last):
        assert result.endswith(_strip(last))
    if not (_strip(first) or _strip(last) or _strip(nickname)):
        assert result == ""
    if not (_strip(last) or _strip(nickname) or _strip(first)):
        assert result == ""


# ============================================================ is_membership_type_valid

def _type_args(rng):
    roll = rng.random()
    if roll < 0.25:
        return (rng.choice(sorted(VALID_TYPES)),)
    if roll < 0.45:
        base = rng.choice(sorted(VALID_TYPES))
        variants = [base.lower(), base.upper(), f" {base}", f"{base} ", f"{base}x", base[:-1], base + "\n"]
        return (rng.choice(variants),)
    if roll < 0.60:
        return (rng.choice([None, 0, 1, 1.5, True, False, b"Full", ("Full",), frozenset({"Full"})]),)
    if roll < 0.70:
        return (rng.choice(["None", "DNR", "Expelled", "Resigned", "0", ""]),)
    return (ph.text(rng),)


@prop("is_membership_type_valid", _type_args)
def membership_type_result_is_a_bool(value):
    assert isinstance(server.is_membership_type_valid(value), bool)


@prop("is_membership_type_valid", _type_args)
def only_the_exact_paying_types_are_valid(value):
    expected = isinstance(value, str) and value in VALID_TYPES
    assert server.is_membership_type_valid(value) is expected


@prop("is_membership_type_valid", lambda rng: (rng.choice(sorted(VALID_TYPES)), rng.choice(["lower", "upper", "pad", "suffix", "truncate"])))
def a_perturbed_valid_type_is_rejected(base, how):
    value = {"lower": base.lower(), "upper": base.upper(), "pad": f" {base} ",
             "suffix": base + "!", "truncate": base[:-1]}[how]
    assert server.is_membership_type_valid(value) is False


# ============================================================ is_membership_expired

def _offset_args(rng):
    offset = rng.choice([-1, 1, rng.randint(-40000, -1), rng.randint(1, 40000)])
    return ((date.today() + timedelta(days=offset)).isoformat(), offset)


@prop("is_membership_expired", _offset_args)
def past_dates_are_expired_and_future_dates_are_not(iso, offset):
    result = server.is_membership_expired(iso)
    assert isinstance(result, bool)
    assert result is (offset < 0)


@prop("is_membership_expired", lambda rng: (rng.randint(-30000, 30000), rng.randint(0, 5000)))
def expiry_is_monotonic_in_the_date(offset, extra):
    """If a later expiration date is already expired, every earlier one is expired too."""
    today = date.today()
    later = (today + timedelta(days=offset)).isoformat()
    earlier = (today + timedelta(days=offset - extra)).isoformat()
    if server.is_membership_expired(later):
        assert server.is_membership_expired(earlier)
    if not server.is_membership_expired(earlier):
        assert not server.is_membership_expired(later)


# ============================================================ build_event_attendee_query

_SELECTS = ["SELECT 1", "SELECT DISTINCT ua.discord_user_id", "SELECT COUNT(*)", "", "SELECT %s"]
_EXTRAS = ["", "AND ua.discord_user_id = %s", "AND a = %s AND b = %s", "AND x LIKE '%%'"]
_SUFFIXES = ["", "LIMIT 1", "ORDER BY 1 LIMIT %s"]


def _query_args(rng):
    select = rng.choice(_SELECTS) if rng.random() < 0.7 else ph.text(rng, 30)
    extra = rng.choice(_EXTRAS) if rng.random() < 0.7 else ph.text(rng, 30)
    suffix = rng.choice(_SUFFIXES) if rng.random() < 0.7 else ph.text(rng, 30)
    return (select, extra, suffix)


@prop("build_event_attendee_query", _query_args)
def the_shared_match_sits_between_select_and_extra_where(select, extra_where, suffix):
    sql = main.build_event_attendee_query(select, extra_where, suffix)
    match = main.EVENT_ATTENDEE_MATCH_SQL
    assert sql.startswith(select)
    assert sql[len(select):len(select) + len(match)] == match
    assert sql.endswith("\n" + suffix)
    assert sql[len(select) + len(match):len(sql) - len(suffix) - 1] == extra_where


@prop("build_event_attendee_query", _query_args)
def placeholders_are_the_sum_of_the_parts_with_the_event_id_first(select, extra_where, suffix):
    sql = main.build_event_attendee_query(select, extra_where, suffix)
    match = main.EVENT_ATTENDEE_MATCH_SQL
    assert sql.count("%s") == sum(p.count("%s") for p in (select, match, extra_where, suffix))
    if "%s" not in select:
        assert sql.index("%s") >= len(select)
        assert sql.index("%s") < len(select) + len(match)  # the event id is the first placeholder


@prop("build_event_attendee_query", lambda rng: (rng.choice(_SELECTS),))
def default_extra_where_and_suffix_leave_a_valid_trailing_newline(select):
    sql = main.build_event_attendee_query(select)
    assert sql == select + main.EVENT_ATTENDEE_MATCH_SQL + "\n"


# ============================================================ format_dm_failure_message

def _http_error(cls, code, status):
    response = MagicMock()
    response.status = status
    response.reason = "reason"
    return cls(response, {"code": code, "message": "m"})


def _dm_args(rng):
    kind = rng.choice(["forbidden_blocked", "forbidden_other", "http", "generic", "blank"])
    if kind == "forbidden_blocked":
        error = _http_error(discord.Forbidden, rng.choice([50007, 50278]), 403)
    elif kind == "forbidden_other":
        error = _http_error(discord.Forbidden, rng.choice([0, 50001, 50013, rng.randint(1, 99999)]), 403)
    elif kind == "http":
        error = _http_error(discord.HTTPException, rng.randint(1, 99999), 500)
    elif kind == "generic":
        error = Exception(ph.text(rng, 40, allow_empty=False))
    else:
        error = rng.choice([ValueError(), KeyError(), Exception("")])
    hint = rng.choice(["", "", "then run !auth again", ph.text(rng, 20)])
    return (ph.text(rng, 30), rng.randint(0, 2**63 - 1), ph.text(rng, 30, allow_empty=False), error, hint)


@prop("format_dm_failure_message", _dm_args)
def message_names_the_member_the_failure_and_how_to_fix_it(name, member_id, what, error, hint):
    msg = main.format_dm_failure_message(name, member_id, what, error, hint)
    assert isinstance(msg, str)
    assert msg.startswith("⚠️ Could not DM ")
    assert what in msg and name in msg
    assert f"<@{member_id}>" in msg and f"id {member_id}" in msg
    assert msg.endswith(".")
    assert "Privacy Settings" in msg
    if hint:
        assert f", {hint}." in msg


@prop("format_dm_failure_message", _dm_args)
def blocked_dms_get_the_privacy_reason_and_anything_else_the_error_text(name, member_id, what, error, hint):
    msg = main.format_dm_failure_message(name, member_id, what, error, hint)
    blocked = isinstance(error, discord.Forbidden) and error.code in (50007, 50278)
    if blocked:
        assert "the member's privacy settings block DMs from this bot" in msg
    else:
        reason = str(error) or type(error).__name__
        assert f": {reason}. " in msg
        assert "privacy settings block DMs" not in msg


# ============================================================ MyClient._classify_unauthorized

_NOW = datetime(2026, 6, 15, 12, 0, 0)


def _classify_args(rng):
    grace = rng.choice([0, 1, 1, 2, 7, rng.randint(0, 40)])
    now = _NOW + timedelta(seconds=rng.randint(0, 10**7))
    roll = rng.random()
    if roll < 0.15:
        elapsed = None
    elif roll < 0.35:
        elapsed = timedelta(days=grace)                                    # exactly the boundary
    elif roll < 0.45:
        elapsed = timedelta(days=grace) - timedelta(seconds=rng.randint(1, 5))
    elif roll < 0.55:
        elapsed = -timedelta(seconds=rng.randint(1, 10**7))                # clock skew: notified in the future
    else:
        elapsed = timedelta(seconds=rng.randint(0, 60 * 86400))
    entry = None if elapsed is None else (now - elapsed,)
    return (entry, now, grace, elapsed)


@prop("MyClient._classify_unauthorized", _classify_args)
def classification_is_one_of_three_actions_and_follows_the_grace_window(entry, now, grace, elapsed):
    result = main.MyClient._classify_unauthorized(entry, now, grace_days=grace)
    assert result in {"insert", "wait", "remove"}
    if entry is None:
        assert result == "insert"
    else:
        assert result != "insert"
        assert result == ("remove" if elapsed >= timedelta(days=grace) else "wait")


@prop("MyClient._classify_unauthorized", _classify_args)
def removal_never_comes_before_the_grace_period_and_clock_skew_waits(entry, now, grace, elapsed):
    result = main.MyClient._classify_unauthorized(entry, now, grace_days=grace)
    if elapsed is not None and elapsed < timedelta(days=grace):
        assert result == "wait"
    if elapsed is not None and elapsed < timedelta(0):
        assert result == "wait"
    if elapsed is not None and elapsed == timedelta(days=grace):
        assert result == "remove"


@prop("MyClient._classify_unauthorized", lambda rng: (rng.randint(0, 30), rng.randint(0, 60 * 86400), rng.randint(0, 10**6)))
def once_removable_always_removable_as_time_passes(grace, elapsed_seconds, later_seconds):
    notified = _NOW - timedelta(seconds=elapsed_seconds)
    first = main.MyClient._classify_unauthorized((notified,), _NOW, grace_days=grace)
    later = main.MyClient._classify_unauthorized((notified,), _NOW + timedelta(seconds=later_seconds), grace_days=grace)
    if first == "remove":
        assert later == "remove"


def test_default_grace_period_is_applied_when_not_given():
    notified = _NOW - timedelta(days=1)
    assert main.MyClient._classify_unauthorized((notified,), _NOW) == "remove"
    assert main.MyClient._classify_unauthorized((_NOW - timedelta(hours=23),), _NOW) == "wait"
    assert main.MyClient._classify_unauthorized(None, _NOW) == "insert"


# ================================================================== run + configuration

@pytest.mark.parametrize("p", ph.PROPERTIES, ids=[p.name for p in ph.PROPERTIES])
def test_property_holds_for_1000_examples(p):
    assert p.run() == 1000


def test_each_of_the_six_functions_has_at_least_one_property():
    covered = {p.target for p in ph.PROPERTIES}
    assert SIX_TARGETS <= covered, f"no property for: {sorted(SIX_TARGETS - covered)}"


def test_every_property_is_configured_for_1000_examples():
    assert ph.EXAMPLES == 1000
    assert [p.name for p in ph.PROPERTIES if p.examples != 1000] == []


def test_a_falsified_property_is_reported_with_its_example_and_seed():
    broken = ph.Property(name="always_false", target="x", gen=lambda rng: (rng.randint(0, 9),),
                         check=lambda n: (_ for _ in ()).throw(AssertionError("nope")))
    with pytest.raises(AssertionError, match="always_false falsified at example 0 .*seed"):
        broken.run()
