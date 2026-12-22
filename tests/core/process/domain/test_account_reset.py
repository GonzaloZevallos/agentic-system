"""`account_reset.reset_at`: the stated reset of an account limit, as a bounded datetime
(ADR-0039, addendum GH-381)."""

from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from agentic.core.process.domain.account_reset import reset_at
from agentic.core.process.domain.rules import SESSION_WINDOW, SESSION_WINDOW_MARGIN, WEEK_WINDOW

BUENOS_AIRES = timezone(timedelta(hours=-3))
ISSUE_MESSAGE = (
    "You've hit your session limit · resets 5:40am (America/Argentina/Buenos_Aires) "
    "(terminal reason: api_error, HTTP 429, exit code 1)"
)


def test_the_window_constants_say_what_the_provider_does():
    assert SESSION_WINDOW == timedelta(hours=5)
    assert SESSION_WINDOW_MARGIN == timedelta(minutes=10)


def test_the_issue_message_observed_at_one_am_resets_at_540_that_day():
    observed = datetime(2026, 10, 27, 1, 0, tzinfo=BUENOS_AIRES)
    assert reset_at(ISSUE_MESSAGE, observed) == datetime(2026, 10, 27, 5, 40, tzinfo=BUENOS_AIRES)


def test_the_result_is_in_the_stated_zone_whatever_zone_observed_at_came_in():
    observed = datetime(2026, 10, 27, 4, 0, tzinfo=UTC)  # 01:00 in Buenos Aires
    result = reset_at(ISSUE_MESSAGE, observed)
    assert result == datetime(2026, 10, 27, 8, 40, tzinfo=UTC)
    assert result is not None and result.utcoffset() == timedelta(hours=-3)


def test_observed_after_the_reset_the_next_occurrence_is_a_day_away_and_is_refused():
    observed = datetime(2026, 10, 27, 5, 41, tzinfo=BUENOS_AIRES)
    assert reset_at(ISSUE_MESSAGE, observed) is None


def test_observed_exactly_at_the_reset_is_refused_because_it_is_not_strictly_after():
    observed = datetime(2026, 10, 27, 5, 40, tzinfo=BUENOS_AIRES)
    assert reset_at(ISSUE_MESSAGE, observed) is None


def test_observed_the_evening_before_is_beyond_the_window_and_is_refused():
    observed = datetime(2026, 10, 26, 23, 0, tzinfo=BUENOS_AIRES)
    assert reset_at(ISSUE_MESSAGE, observed) is None


def test_the_window_ends_inclusive_at_five_hours_ten_minutes():
    reset = datetime(2026, 10, 27, 5, 40, tzinfo=BUENOS_AIRES)
    edge = reset - SESSION_WINDOW - SESSION_WINDOW_MARGIN
    assert reset_at(ISSUE_MESSAGE, edge) == reset
    assert reset_at(ISSUE_MESSAGE, edge - timedelta(minutes=1)) is None


def test_an_hour_without_minutes_and_pm_is_read():
    observed = datetime(2026, 10, 27, 14, 0, tzinfo=BUENOS_AIRES)
    text = "You've hit your usage limit · resets 7pm (America/Argentina/Buenos_Aires)"
    assert reset_at(text, observed) == datetime(2026, 10, 27, 19, 0, tzinfo=BUENOS_AIRES)


def test_a_reset_at_1040am_inside_the_window_is_accepted():
    observed = datetime(2026, 10, 27, 7, 0, tzinfo=BUENOS_AIRES)
    text = ISSUE_MESSAGE.replace("5:40am", "10:40am")
    assert reset_at(text, observed) == datetime(2026, 10, 27, 10, 40, tzinfo=BUENOS_AIRES)


def test_twelve_am_is_midnight_and_twelve_pm_is_noon():
    observed = datetime(2026, 10, 27, 20, 0, tzinfo=BUENOS_AIRES)
    midnight = reset_at("resets 12:30am (America/Argentina/Buenos_Aires)", observed)
    assert midnight == datetime(2026, 10, 28, 0, 30, tzinfo=BUENOS_AIRES)
    noon = reset_at("resets 12pm (America/Argentina/Buenos_Aires)", observed.replace(hour=9))
    assert noon == datetime(2026, 10, 27, 12, 0, tzinfo=BUENOS_AIRES)


@pytest.mark.parametrize(
    "text",
    [
        "You've hit your session limit · resets 5:40am (Mars/Olympus_Mons)",
        "You've hit your session limit · resets 5:40am",
        "HTTP 429 rate limited, try again later",
        "",
        "resets 25:40am (America/Argentina/Buenos_Aires)",
        "resets 13pm (America/Argentina/Buenos_Aires)",
        "resets 5:99am (America/Argentina/Buenos_Aires)",
        "resets 0am (America/Argentina/Buenos_Aires)",
    ],
)
def test_an_unknown_zone_or_any_other_text_returns_none(text):
    observed = datetime(2026, 10, 27, 1, 0, tzinfo=BUENOS_AIRES)
    assert reset_at(text, observed) is None


def test_a_naive_observed_at_is_refused_loudly():
    with pytest.raises(ValueError, match="timezone-aware"):
        reset_at(ISSUE_MESSAGE, datetime(2026, 10, 27, 1, 0))


# --- GH-1455: the weekly limit states a dated reset ------------------------------------

DATED_TAIL = " (terminal reason: api_error, HTTP 429, exit code 1)"
BA_ZONE = "America/Argentina/Buenos_Aires"


@pytest.mark.parametrize(
    ("text", "observed", "expected"),
    [
        (  # agentic GH-1276
            f"You've hit your weekly limit · resets Nov 30, 11am ({BA_ZONE}){DATED_TAIL}",
            datetime(2026, 11, 27, 9, 0, tzinfo=BUENOS_AIRES),
            datetime(2026, 11, 30, 11, 0, tzinfo=BUENOS_AIRES),
        ),
        (  # apostrophe GH-1624: 12pm is noon
            f"You've hit your weekly limit · resets Dec 21, 12pm ({BA_ZONE}){DATED_TAIL}",
            datetime(2026, 12, 19, 22, 30, tzinfo=BUENOS_AIRES),
            datetime(2026, 12, 21, 12, 0, tzinfo=BUENOS_AIRES),
        ),
        (  # GH-522
            f"You've hit your weekly limit · resets Nov 23, 11am ({BA_ZONE}){DATED_TAIL}",
            datetime(2026, 11, 20, 15, 0, tzinfo=BUENOS_AIRES),
            datetime(2026, 11, 23, 11, 0, tzinfo=BUENOS_AIRES),
        ),
        (  # GH-1280
            f"You've hit your weekly limit · resets Dec 14, 12pm ({BA_ZONE}){DATED_TAIL}",
            datetime(2026, 12, 12, 8, 0, tzinfo=BUENOS_AIRES),
            datetime(2026, 12, 14, 12, 0, tzinfo=BUENOS_AIRES),
        ),
        (  # gym-saas GH-17
            "You've hit your individual spend limit · run /usage-credits to ask your admin for a "
            f"higher limit · your weekly limit resets Sep 21, 11am ({BA_ZONE}){DATED_TAIL}",
            datetime(2026, 9, 18, 10, 0, tzinfo=BUENOS_AIRES),
            datetime(2026, 9, 21, 11, 0, tzinfo=BUENOS_AIRES),
        ),
        (  # minutes are optional, not required
            f"You've hit your weekly limit · resets Dec 21, 12:30pm ({BA_ZONE})",
            datetime(2026, 12, 19, 22, 30, tzinfo=BUENOS_AIRES),
            datetime(2026, 12, 21, 12, 30, tzinfo=BUENOS_AIRES),
        ),
    ],
)
def test_the_dated_weekly_reset_is_read_as_that_instant(text, observed, expected):
    result = reset_at(text, observed)
    assert result == expected
    assert result is not None and result.utcoffset() == timedelta(hours=-3)


def test_the_year_rolls_over_when_the_date_is_already_past_this_year():
    observed = datetime(2026, 12, 31, 23, 0, tzinfo=BUENOS_AIRES)
    text = f"resets Jan 2, 11am ({BA_ZONE})"
    assert reset_at(text, observed) == datetime(2027, 1, 2, 11, 0, tzinfo=BUENOS_AIRES)


def test_the_year_is_taken_in_the_declared_zone_not_in_utc():
    # 01:30 UTC on 1 Jan 2027 is still 31 Dec 2026 in Buenos Aires: Jan 2 is next year there.
    observed = datetime(2027, 1, 1, 1, 30, tzinfo=UTC)
    text = f"resets Jan 2, 11am ({BA_ZONE})"
    assert reset_at(text, observed) == datetime(2027, 1, 2, 11, 0, tzinfo=BUENOS_AIRES)
    # Declared zone ahead of UTC: 23:30 UTC on 31 Dec is already 1 Jan 2027 in Tokyo, so
    # "Jan 2" is in 2027 and Dec 31 would be a past date of 2027, never of 2026.
    observed = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
    assert reset_at("resets Jan 2, 11am (Asia/Tokyo)", observed) == datetime(
        2027, 1, 2, 11, 0, tzinfo=ZoneInfo("Asia/Tokyo")
    )


def test_a_dated_reset_just_inside_seven_days_is_accepted_and_just_outside_is_refused():
    reset = datetime(2026, 12, 21, 12, 0, tzinfo=BUENOS_AIRES)
    text = f"resets Dec 21, 12pm ({BA_ZONE})"
    edge = reset - WEEK_WINDOW - SESSION_WINDOW_MARGIN
    assert reset_at(text, edge) == reset
    assert reset_at(text, edge - timedelta(minutes=1)) is None


def test_a_dated_reset_in_the_past_or_exactly_now_is_refused():
    text = f"resets Dec 21, 12pm ({BA_ZONE})"
    assert reset_at(text, datetime(2026, 12, 21, 12, 0, tzinfo=BUENOS_AIRES)) is None
    assert reset_at(text, datetime(2026, 12, 21, 12, 1, tzinfo=BUENOS_AIRES)) is None


@pytest.mark.parametrize(
    "text",
    [
        f"resets Feb 29, 11am ({BA_ZONE})",  # 2027 is not a leap year
        f"resets Nov 30 at 11am ({BA_ZONE})",
        f"resets Nov 30 11am ({BA_ZONE})",  # no comma
        f"resets Foo 30, 11am ({BA_ZONE})",
        f"resets November 30, 11am ({BA_ZONE})",  # three-letter abbreviation only
        "resets Nov 30, 11am (Mars/Olympus_Mons)",
        f"resets Nov 30, 13pm ({BA_ZONE})",
        f"resets Nov 31, 11am ({BA_ZONE})",
        "resets Nov 30, 11am",
    ],
)
def test_a_dated_clause_that_is_not_the_recognised_form_returns_none(text):
    observed = datetime(2027, 2, 27, 9, 0, tzinfo=BUENOS_AIRES)
    if "Nov" in text:
        observed = datetime(2026, 11, 27, 9, 0, tzinfo=BUENOS_AIRES)
    assert reset_at(text, observed) is None
