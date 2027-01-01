"""Cron parser/expander tests, including the DOM/DOW OR trap."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from wallclock.cron import Cron, cron_dow, parse_cron
from wallclock.errors import SpecError


def test_simple_daily() -> None:
    c = parse_cron("30 2 * * *")
    assert c.minute == {30} and c.hour == {2}
    assert c.day_matches(date(2026, 6, 1))
    assert c.times_of_day() == [(2, 30)]


def test_steps_ranges_lists() -> None:
    c = parse_cron("*/15 9-17/4 1,15 * *")
    assert c.minute == {0, 15, 30, 45}
    assert c.hour == {9, 13, 17}
    assert c.dom == {1, 15}
    assert c.dow == set(range(7))


def test_month_and_dow_names_are_case_insensitive() -> None:
    c = parse_cron("0 0 * jan,MAr mon-Fri")
    assert c.month == {1, 3}
    assert c.dow == {1, 2, 3, 4, 5}


def test_sunday_may_be_7() -> None:
    assert parse_cron("0 0 * * 7").dow == {0}
    assert parse_cron("0 0 * * 0").dow == {0}
    assert parse_cron("0 0 * * 5-7").dow == {5, 6, 0}


def test_macros() -> None:
    assert parse_cron("@daily") == parse_cron("0 0 * * *")
    assert parse_cron("@midnight") == parse_cron("0 0 * * *")
    assert parse_cron("@hourly") == parse_cron("0 * * * *")
    assert parse_cron("@weekly") == parse_cron("0 0 * * 0")
    assert parse_cron("@monthly") == parse_cron("0 0 1 * *")
    assert parse_cron("@yearly") == parse_cron("0 0 1 1 *")
    assert parse_cron("@annually") == parse_cron("0 0 1 1 *")


@pytest.mark.parametrize(
    "macro,expected",
    [
        ("@yearly", "0 0 1 1 *"),
        ("@annually", "0 0 1 1 *"),
        ("@monthly", "0 0 1 * *"),
        ("@weekly", "0 0 * * 0"),
        ("@daily", "0 0 * * *"),
        ("@midnight", "0 0 * * *"),
        ("@hourly", "0 * * * *"),
        ("  @DAILY  ", "0 0 * * *"),
        ("\t@Hourly\n", "0 * * * *"),
        ("@AnNuAlLy", "0 0 1 1 *"),
        ("  @MIDNIGHT ", "0 0 * * *"),
        ("@Weekly", "0 0 * * 0"),
        ("@MONTHLY", "0 0 1 * *"),
        ("@YEARLY", "0 0 1 1 *"),
    ],
)
def test_macros_case_insensitive_and_trimmed(macro: str, expected: str) -> None:
    parsed = parse_cron(macro)
    canonical = parse_cron(expected)
    assert parsed == canonical
    assert parsed.expr == expected
    assert not parsed.or_semantics()


@pytest.mark.parametrize("expr", ["@reboot", "@REBOOT", "  @Reboot\t"])
def test_reboot_macro_rejected_with_clear_error(expr: str) -> None:
    with pytest.raises(SpecError, match=r"event-driven.*wall-clock"):
        parse_cron(expr)


@pytest.mark.parametrize("expr", ["@nope", "@biweekly", "@daily extra", "@"])
def test_unknown_macros_raise_with_supported_list(expr: str) -> None:
    with pytest.raises(SpecError, match=r"unknown cron macro.*@daily"):
        parse_cron(expr)


def test_macros_work_with_check_diff_and_repair(capsys) -> None:
    from wallclock.cli import main

    # Santiago shifts clocks at midnight, so @daily skips a run in September 2026.
    code = main(
        [
            "check", "--cron", "@daily", "--tz", "America/Santiago",
            "--from", "2026-08-15", "--to", "2026-10-01", "--min-per-day", "1",
        ]
    )
    assert code == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "min_per_day" in out and "skipped_occurrence" in out

    # Moving @daily to 01:00 fixes the midnight DST hole.
    code = main(
        [
            "diff", "--a-cron", "@daily", "--b-cron", "0 1 * * *",
            "--tz", "America/Santiago", "--from", "2026-08-15", "--to", "2026-10-01",
            "--min-per-day", "1", "--fail-on", "regression",
        ]
    )
    assert code == 0
    assert "verdict: improved" in capsys.readouterr().out

    # Repair synthesizes verified fixes for a macro schedule.
    code = main(
        [
            "repair", "--cron", "@daily", "--tz", "America/Santiago",
            "--from", "2026-08-15", "--to", "2026-10-01", "--min-per-day", "1",
        ]
    )
    assert code == 1
    assert "verified repairs" in capsys.readouterr().out

    # @hourly skips 02:00 on Berlin spring-forward day, leaving only 23 runs that day.
    code = main(
        [
            "check", "--cron", "@hourly", "--tz", "Europe/Berlin",
            "--from", "2026-03-28", "--to", "2026-03-30", "--min-per-day", "24",
        ]
    )
    assert code == 1
    out = capsys.readouterr().out
    assert "min_per_day" in out and "skipped_occurrence" in out

    # @reboot exits 2 via CLI with an explanation.
    code = main(
        [
            "check", "--cron", "@reboot", "--tz", "UTC",
            "--from", "2026-01-01", "--to", "2026-02-01",
        ]
    )
    assert code == 2
    assert "event-driven" in capsys.readouterr().err


def test_dom_dow_are_ored_when_neither_is_starred() -> None:
    c = parse_cron("0 0 1 * 1")  # "the 1st or any Monday" -- a classic bug
    assert c.or_semantics()
    assert c.day_matches(date(2026, 6, 1))  # Monday AND the 1st
    assert c.day_matches(date(2026, 6, 8))  # Monday only
    assert c.day_matches(date(2026, 7, 1))  # the 1st only
    assert not c.day_matches(date(2026, 6, 2))  # plain Tuesday
    assert c.only_one_of_dom_dow(date(2026, 6, 8))
    assert not c.only_one_of_dom_dow(date(2026, 6, 1))


def test_a_starred_field_flips_or_to_and() -> None:
    # Vixie flags a field as "star" when its text starts with '*', so */2 counts.
    c = parse_cron("0 0 */2 * 1")
    assert c.dom_star and not c.dow_star
    assert not c.or_semantics()
    assert c.day_matches(date(2026, 6, 1))  # odd day + Monday
    assert not c.day_matches(date(2026, 6, 8))  # Monday but even
    assert not c.day_matches(date(2026, 6, 3))  # odd but Wednesday


def test_star_dom_restricts_to_dow_only() -> None:
    c = parse_cron("0 0 * * 1")
    assert c.day_matches(date(2026, 6, 1))
    assert not c.day_matches(date(2026, 6, 2))


def test_star_dow_restricts_to_dom_only() -> None:
    c = parse_cron("0 0 15 * *")
    assert c.day_matches(date(2026, 6, 15))
    assert not c.day_matches(date(2026, 6, 16))


def test_month_filter_is_always_anded() -> None:
    c = parse_cron("0 0 1 2 *")
    assert c.day_matches(date(2026, 2, 1))
    assert not c.day_matches(date(2026, 3, 1))


def test_iter_local_is_half_open_and_sorted() -> None:
    c = parse_cron("0 12 * * *")
    got = list(c.iter_local(datetime(2026, 1, 1), datetime(2026, 1, 4)))
    assert got == [datetime(2026, 1, 1, 12), datetime(2026, 1, 2, 12), datetime(2026, 1, 3, 12)]


def test_iter_local_handles_empty_window() -> None:
    assert list(parse_cron("* * * * *").iter_local(datetime(2026, 1, 1), datetime(2026, 1, 1))) == []


def test_cron_dow_matches_python() -> None:
    assert cron_dow(date(2026, 6, 1)) == 1  # Monday
    assert cron_dow(date(2026, 6, 7)) == 0  # Sunday


@pytest.mark.parametrize(
    "expr",
    [
        "",
        "   ",
        "* * * *",
        "* * * * * *",
        "60 * * * *",
        "* 24 * * *",
        "* * 0 * *",
        "* * 32 * *",
        "* * * 13 *",
        "* * * * 8",
        "*/0 * * * *",
        "1-0 * * * *",
        "10-5 * * * *",
        "? * * * *",
        "@nope",
        "x * * * *",
        "1,,2 * * * *",
        "1/ * * * *",
    ],
)
def test_bad_expressions_raise(expr: str) -> None:
    with pytest.raises(SpecError):
        parse_cron(expr)


def test_equality_and_str() -> None:
    assert Cron.parse("0  0  *  * *") == Cron.parse("@daily")
    assert Cron.parse("0 0 * * *").expr == "0 0 * * *"
