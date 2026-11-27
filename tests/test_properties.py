"""Property tests on mesbot's six pure decision and formatting functions (FR-15, AC-13).

Each property runs 1,000 generated examples (``PROPERTY_SETTINGS``) and states an invariant of
the function. ``test_every_property_is_configured_for_1000_examples`` reads the configuration back
so the number cannot drift, and ``test_each_function_has_a_property`` checks all six are covered.
"""
import datetime
from unittest.mock import MagicMock

import pytest
from hypothesis import given, settings, strategies as st, HealthCheck

import discord
import main
import name_utils
import server

EXAMPLES = 1000
PROPERTY_SETTINGS = settings(max_examples=EXAMPLES, deadline=None, derandomize=False, database=None,
                             suppress_health_check=list(HealthCheck))

names = st.one_of(st.none(), st.text(max_size=60), st.just(""), st.just("   "),
                  st.text(alphabet=" \t\n 　", max_size=5))
real_names = st.text(min_size=1, max_size=40).filter(lambda s: s.strip() != "")


# --- format_member_name -------------------------------------------------------------------------

@PROPERTY_SETTINGS
@given(names, names, names)
def test_format_member_name_is_always_a_trimmed_string(first, last, nick):
    out = name_utils.format_member_name(first, last, nick)
    assert isinstance(out, str)
    assert out == out.strip()


@PROPERTY_SETTINGS
@given(names, names, real_names)
def test_format_member_name_prefers_the_nickname_and_ignores_first_name(first, last, nick):
    out = name_utils.format_member_name(first, last, nick)
    assert out.startswith(nick.strip())
    assert out == name_utils.format_member_name("something else", last, nick)


@PROPERTY_SETTINGS
@given(real_names, names)
def test_format_member_name_without_a_nickname_uses_first_name(first, last):
    for blank_nick in (None, "", "   "):
        out = name_utils.format_member_name(first, last, blank_nick)
        assert out.startswith(first.strip())
        assert out.endswith((last or "").strip())


@PROPERTY_SETTINGS
@given(st.one_of(st.none(), st.text(alphabet=" \t\n", max_size=4)),
       st.one_of(st.none(), st.text(alphabet=" \t\n", max_size=4)),
       st.one_of(st.none(), st.text(alphabet=" \t\n", max_size=4)))
def test_format_member_name_is_empty_when_every_field_is_blank(first, last, nick):
    assert name_utils.format_member_name(first, last, nick) == ""


# --- is_membership_type_valid -------------------------------------------------------------------

scalars = st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=True), st.text(max_size=20),
                    st.sampled_from(["Full", "Trial", "Monthly", "None", "DNR", "Expelled", "Resigned",
                                     "full", "FULL", " Full", "Full ", "0", ""]))


@PROPERTY_SETTINGS
@given(scalars)
def test_membership_type_is_valid_only_for_the_three_paying_types(value):
    assert server.is_membership_type_valid(value) is (value in ("Full", "Trial", "Monthly"))


@PROPERTY_SETTINGS
@given(st.text(max_size=20).filter(lambda s: s not in ("Full", "Trial", "Monthly")))
def test_membership_type_rejects_every_other_string(value):
    assert server.is_membership_type_valid(value) is False


# --- is_membership_expired ----------------------------------------------------------------------

dates = st.dates(min_value=datetime.date(1900, 1, 1), max_value=datetime.date(2200, 12, 31))


@PROPERTY_SETTINGS
@given(dates)
def test_expiry_matches_the_calendar_for_dates_not_today(d):
    today = datetime.date.today()
    if d == today:
        return
    assert server.is_membership_expired(d.strftime("%Y-%m-%d")) is (d < today)


@PROPERTY_SETTINGS
@given(dates, dates)
def test_expiry_is_monotonic_in_the_date(d1, d2):
    lo, hi = sorted((d1, d2))
    if server.is_membership_expired(hi.strftime("%Y-%m-%d")):
        assert server.is_membership_expired(lo.strftime("%Y-%m-%d"))


@PROPERTY_SETTINGS
@given(st.text(max_size=30))
def test_expiry_either_answers_or_rejects_a_bad_date_with_value_error(text):
    try:
        result = server.is_membership_expired(text)
    except ValueError:
        return
    assert isinstance(result, bool)


# --- build_event_attendee_query -----------------------------------------------------------------

sql_bits = st.text(alphabet=st.characters(blacklist_characters="%", blacklist_categories=("Cs",)), max_size=40)
extra_bits = st.lists(st.sampled_from(["AND a = %s", "AND b = 1", "AND c IN (%s, %s)", ""]), max_size=3).map(" ".join)


@PROPERTY_SETTINGS
@given(sql_bits, extra_bits, sql_bits)
def test_event_query_always_embeds_the_shared_match_between_select_and_suffix(select, extra, suffix):
    q = main.build_event_attendee_query(select, extra, suffix)
    assert q.startswith(select)
    assert q.endswith(suffix)
    assert main.EVENT_ATTENDEE_MATCH_SQL in q
    assert q.index(main.EVENT_ATTENDEE_MATCH_SQL) == len(select)


@PROPERTY_SETTINGS
@given(sql_bits, extra_bits, sql_bits)
def test_event_query_event_id_placeholder_comes_first_and_the_count_adds_up(select, extra, suffix):
    q = main.build_event_attendee_query(select, extra, suffix)
    assert q.count("%s") == 1 + extra.count("%s")
    assert q.index("%s") < len(select) + len(main.EVENT_ATTENDEE_MATCH_SQL)
    if extra.count("%s"):
        assert q.index(extra) > q.index("%s")


@PROPERTY_SETTINGS
@given(sql_bits)
def test_event_query_defaults_add_no_extra_conditions(select):
    q = main.build_event_attendee_query(select)
    assert q == f"{select}{main.EVENT_ATTENDEE_MATCH_SQL}\n"


# --- format_dm_failure_message ------------------------------------------------------------------

texts = st.text(min_size=1, max_size=30).filter(lambda s: s.strip() != "")
ids = st.integers(min_value=0, max_value=2**63 - 1)


def _forbidden(code):
    return discord.Forbidden(MagicMock(status=403, reason="Forbidden"), {"code": code, "message": "m"})


generic_errors = st.one_of(texts.map(Exception), st.just(Exception("")), st.integers(0, 99999).map(_forbidden)
                           .filter(lambda e: e.code not in (50007, 50278)))


@PROPERTY_SETTINGS
@given(texts, ids, texts, generic_errors, st.text(max_size=30))
def test_dm_failure_message_names_the_member_the_item_and_the_reason(name, member_id, what, err, hint):
    msg = main.format_dm_failure_message(name, member_id, what, err, hint)
    assert msg.startswith("⚠️ Could not DM ")
    assert name in msg and what in msg
    assert f"<@{member_id}>" in msg and f"id {member_id}" in msg
    assert msg.endswith(".")
    assert (str(err) or type(err).__name__) in msg
    if hint:
        assert hint in msg


@PROPERTY_SETTINGS
@given(texts, ids, texts, st.sampled_from([50007, 50278]), st.text(max_size=20))
def test_dm_failure_message_reports_blocked_dms_for_privacy_codes(name, member_id, what, code, hint):
    msg = main.format_dm_failure_message(name, member_id, what, _forbidden(code), hint)
    assert "privacy settings block DMs" in msg


@PROPERTY_SETTINGS
@given(texts, ids, texts, st.text(max_size=20))
def test_dm_failure_message_always_carries_the_fix_advice(name, member_id, what, hint):
    msg = main.format_dm_failure_message(name, member_id, what, Exception("x"), hint)
    assert "Privacy Settings" in msg


# --- MyClient._classify_unauthorized ------------------------------------------------------------

moments = st.datetimes(min_value=datetime.datetime(2000, 1, 1), max_value=datetime.datetime(2100, 1, 1))
grace = st.integers(min_value=0, max_value=400)


@PROPERTY_SETTINGS
@given(moments, grace)
def test_unflagged_members_are_always_inserted(now, grace_days):
    assert main.MyClient._classify_unauthorized(None, now, grace_days) == "insert"


@PROPERTY_SETTINGS
@given(moments, moments, grace)
def test_classification_is_one_of_three_and_follows_elapsed_days(notified, now, grace_days):
    out = main.MyClient._classify_unauthorized((notified,), now, grace_days)
    assert out in {"insert", "wait", "remove"}
    assert out == ("remove" if (now - notified).days >= grace_days else "wait")


@PROPERTY_SETTINGS
@given(moments, grace, st.integers(min_value=0, max_value=86399))
def test_removal_starts_exactly_at_the_grace_boundary(notified, grace_days, extra_seconds):
    at_boundary = notified + datetime.timedelta(days=grace_days, seconds=extra_seconds)
    assert main.MyClient._classify_unauthorized((notified,), at_boundary, grace_days) == "remove"
    if grace_days >= 1:
        just_before = notified + datetime.timedelta(days=grace_days) - datetime.timedelta(seconds=1)
        assert main.MyClient._classify_unauthorized((notified,), just_before, grace_days) == "wait"


@PROPERTY_SETTINGS
@given(moments, st.integers(min_value=1, max_value=10**6), grace)
def test_clock_skew_never_removes_a_role(notified, skew_seconds, grace_days):
    now = notified - datetime.timedelta(seconds=skew_seconds)
    assert main.MyClient._classify_unauthorized((notified,), now, grace_days) == "wait"


@PROPERTY_SETTINGS
@given(moments, moments, grace)
def test_more_elapsed_time_never_turns_remove_back_into_wait(notified, now, grace_days):
    later = now + datetime.timedelta(days=3)
    if main.MyClient._classify_unauthorized((notified,), now, grace_days) == "remove":
        assert main.MyClient._classify_unauthorized((notified,), later, grace_days) == "remove"


# --- AC-13: the configuration and coverage of the six functions ---------------------------------

PROPERTY_TESTS = {
    "format_member_name": [test_format_member_name_is_always_a_trimmed_string,
                           test_format_member_name_prefers_the_nickname_and_ignores_first_name,
                           test_format_member_name_without_a_nickname_uses_first_name,
                           test_format_member_name_is_empty_when_every_field_is_blank],
    "is_membership_type_valid": [test_membership_type_is_valid_only_for_the_three_paying_types,
                                 test_membership_type_rejects_every_other_string],
    "is_membership_expired": [test_expiry_matches_the_calendar_for_dates_not_today,
                              test_expiry_is_monotonic_in_the_date,
                              test_expiry_either_answers_or_rejects_a_bad_date_with_value_error],
    "build_event_attendee_query": [test_event_query_always_embeds_the_shared_match_between_select_and_suffix,
                                   test_event_query_event_id_placeholder_comes_first_and_the_count_adds_up,
                                   test_event_query_defaults_add_no_extra_conditions],
    "format_dm_failure_message": [test_dm_failure_message_names_the_member_the_item_and_the_reason,
                                  test_dm_failure_message_reports_blocked_dms_for_privacy_codes,
                                  test_dm_failure_message_always_carries_the_fix_advice],
    "MyClient._classify_unauthorized": [test_unflagged_members_are_always_inserted,
                                        test_classification_is_one_of_three_and_follows_elapsed_days,
                                        test_removal_starts_exactly_at_the_grace_boundary,
                                        test_clock_skew_never_removes_a_role,
                                        test_more_elapsed_time_never_turns_remove_back_into_wait],
}


def test_each_function_has_a_property():
    assert set(PROPERTY_TESTS) == {
        "format_member_name", "is_membership_type_valid", "is_membership_expired",
        "build_event_attendee_query", "format_dm_failure_message", "MyClient._classify_unauthorized"}
    for fn_name, props in PROPERTY_TESTS.items():
        assert len(props) >= 1, fn_name


def test_every_property_is_configured_for_1000_examples():
    for fn_name, props in PROPERTY_TESTS.items():
        for prop in props:
            cfg = prop._hypothesis_internal_use_settings
            assert cfg.max_examples == 1000, (fn_name, prop.__name__)
            assert cfg.deadline is None


def test_every_property_test_in_this_file_is_listed_for_a_function():
    import sys
    mod = sys.modules[__name__]
    hyp = {n for n, v in vars(mod).items() if n.startswith("test_") and hasattr(v, "hypothesis")}
    listed = {p.__name__ for props in PROPERTY_TESTS.values() for p in props}
    assert hyp == listed
