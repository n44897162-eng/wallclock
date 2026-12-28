"""Regression tests for the audit findings F-001 .. F-024 and adjacent fixes."""

from __future__ import annotations

import importlib.util
import json
import re
from datetime import date, datetime, timedelta, timezone

import pytest

from wallclock.cli import _add_months, main
from wallclock.cron import parse_cron
from wallclock.diff import diff
from wallclock.errors import HorizonError, SpecError
from wallclock.repair import repair
from wallclock.report import render_html, render_ics, render_markdown
from wallclock.rrule import parse_rrule
from wallclock.schedule import Schedule
from wallclock.tz import Policy, Transition, Zone, get_zone, tzdata_version
from wallclock.verify import Finding, Report, Simulation, parse_duration, verify

UTC = timezone.utc


def u(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


# -- F-001: margin-only recurrences must not hide never_fires -----------------
def test_f001_margin_only_recurrence_is_not_counted_in_window() -> None:
    s = Schedule.from_rrule("FREQ=YEARLY;COUNT=1", "2025-12-31T12:00", "UTC")
    report = verify(s, [{"max_gap": "26h"}], u(2026, 1, 1), u(2027, 1, 1))
    assert not report.ok
    assert report.simulation.recurrences == 0
    assert report.simulation.firings == []
    assert "never_fires" in [f.code for f in report.findings]


def test_f001_recurrences_are_not_inflated_by_expansion_margin() -> None:
    s = Schedule.from_cron("0 12 * * *", "UTC")
    report = verify(s, [], u(2026, 1, 1), u(2026, 1, 2))
    assert report.simulation.recurrences == 1
    assert len(report.simulation.firings) == 1


# -- F-002: max_gap must see boundary context ---------------------------------
def test_f002_max_gap_checks_gap_straddling_window_start() -> None:
    s = Schedule.from_cron("30 2 * * *", "Europe/Berlin")
    report = verify(s, [{"max_gap": "26h"}], u(2026, 3, 29, 0, 0), u(2026, 4, 1))
    assert not report.ok
    gaps = [f for f in report.findings if f.code == "max_gap"]
    assert len(gaps) == 1
    assert "1d23h" in gaps[0].message
    assert "2026-03-28T01:30:00Z" in gaps[0].message
    assert "2026-03-30T00:30:00Z" in gaps[0].message


def test_f002_max_gap_checks_gap_straddling_window_end() -> None:
    s = Schedule.from_cron("30 2 * * *", "Europe/Berlin")
    report = verify(s, [{"max_gap": "26h"}], u(2026, 3, 27), u(2026, 3, 29))
    assert not report.ok
    assert any(f.code == "max_gap" for f in report.findings)


def test_f002_max_gap_checks_gap_across_an_empty_window() -> None:
    s = Schedule.from_cron("0 12 * * *", "UTC")
    report = verify(s, [{"max_gap": "23h"}], u(2026, 1, 1, 13), u(2026, 1, 1, 14))
    gaps = [f for f in report.findings if f.code == "max_gap"]
    assert len(gaps) == 1
    assert "1d" in gaps[0].message


# -- F-003: repair evaluates every candidate before truncating ----------------
def test_f003_repair_keeps_utc_anchor_candidate_after_sorting() -> None:
    s = Schedule.from_cron("30 5 * * *", "Europe/Berlin")
    fixes = repair(s, [{"max_gap": "24h"}], u(2026, 3, 27), u(2026, 4, 2))
    assert len(fixes) <= 16
    anchors = [f for f in fixes if f.schedule.anchor == "utc"]
    assert anchors, [f.description for f in fixes]
    assert anchors[0].cost == 3
    keys = [(not f.ok, f.errors, f.cost, f.description) for f in fixes]
    assert keys == sorted(keys)


# -- F-004: aware / numeric-offset UNTIL is rejected cleanly ------------------
@pytest.mark.parametrize(
    "until",
    ["20260101T000000+0200", "2026-01-01T00:00:00+02:00"],
)
def test_f004_until_with_numeric_offset_raises_spec_error(until: str) -> None:
    with pytest.raises(SpecError):
        Schedule.from_rrule(f"FREQ=DAILY;UNTIL={until}", "2026-01-01T09:00", "UTC")


# -- F-005: huge INTERVAL is a SpecError, not OverflowError -------------------
@pytest.mark.parametrize(
    "rule",
    [
        "FREQ=DAILY;INTERVAL=1000000000",
        "FREQ=WEEKLY;INTERVAL=200000000",
        "FREQ=DAILY;INTERVAL=999999999",
    ],
)
def test_f005_large_interval_raises_spec_error(rule: str) -> None:
    with pytest.raises(SpecError):
        Schedule.from_rrule(rule, "2026-01-01T09:00", "UTC")


def test_f005_bounded_interval_still_works() -> None:
    s = Schedule.from_rrule("FREQ=DAILY;INTERVAL=1000000", "2026-01-01T09:00", "UTC")
    assert [f.utc for f in s.fire(u(2026, 1, 1), u(2027, 1, 1))] == [u(2026, 1, 1, 9)]


# -- F-006: old DTSTART + HOURLY fast-forwards to the window ------------------
def test_f006_old_dtstart_hourly_reaches_the_window() -> None:
    s = Schedule.from_rrule("FREQ=HOURLY;UNTIL=20260101T000000", "1970-01-01T00:00", "UTC")
    report = verify(s, [], u(2026, 1, 1), u(2026, 1, 5))
    assert report.ok
    assert len(report.simulation.firings) == 1
    assert report.simulation.recurrences == 1


def test_f006_old_dtstart_daily_reaches_the_window() -> None:
    s = Schedule.from_rrule("FREQ=DAILY;UNTIL=20260101T000000", "1970-01-01T00:00", "UTC")
    report = verify(s, [], u(2026, 1, 1), u(2026, 1, 5))
    assert report.ok
    assert len(report.simulation.firings) == 1


# -- F-007: UTC-anchored RRULE uses the local date of its first firing --------
def test_f007_utc_anchored_rrule_uses_local_first_date() -> None:
    s = Schedule.from_rrule("FREQ=DAILY", "2026-01-01T23:00", "Asia/Tokyo", anchor="utc")
    report = verify(s, [{"min_per_day": 1}], u(2025, 12, 31, 15, 0), u(2026, 1, 5, 15, 0))
    assert report.ok
    assert not [f for f in report.findings if f.code == "min_per_day"]


# -- F-008: large COUNT still has a finite upper bound ------------------------
def test_f008_large_count_last_local_is_computed() -> None:
    rule = parse_rrule("FREQ=HOURLY;COUNT=100001", datetime(2026, 1, 1, 0, 0))
    assert rule.last_local(datetime(2037, 6, 7)) == datetime(2037, 5, 29, 16, 0)


def test_f008_large_count_does_not_create_min_per_day_false_positives() -> None:
    s = Schedule.from_rrule("FREQ=HOURLY;COUNT=100001", "2026-01-01T00:00", "UTC")
    report = verify(s, [{"min_per_day": 1}], u(2037, 5, 25), u(2037, 6, 5))
    assert report.ok
    assert not [f for f in report.findings if f.code == "min_per_day"]


# -- F-009: max_per_day only judges fully covered local dates -----------------
def test_f009_max_per_day_ignores_partial_boundary_dates() -> None:
    s = Schedule.from_cron("30 2 * * *", "Europe/Berlin", policy=Policy(ambiguous="both"))
    report = verify(s, [{"max_per_day": 1}], u(2026, 10, 25, 1, 0), u(2026, 10, 26))
    assert report.ok
    assert not [f for f in report.findings if f.code == "max_per_day"]
    assert any(f.code == "double_fire" for f in report.findings)


# -- F-010: UNTIL=...Z keeps its absolute instant -----------------------------
def test_f010_until_z_filters_ambiguous_later_instant() -> None:
    s = Schedule.from_rrule(
        "FREQ=DAILY;UNTIL=20261025T003000Z",
        "2026-10-24T02:30",
        "Europe/Berlin",
        policy=Policy(ambiguous="both"),
    )
    assert s.until_utc == u(2026, 10, 25, 0, 30)
    assert [f.utc for f in s.fire(u(2026, 10, 24), u(2026, 10, 27))] == [
        u(2026, 10, 24, 0, 30),
        u(2026, 10, 25, 0, 30),
    ]


def test_f010_until_z_drops_later_only_resolution_without_skipped_warning() -> None:
    s = Schedule.from_rrule(
        "FREQ=DAILY;UNTIL=20261025T003000Z",
        "2026-10-24T02:30",
        "Europe/Berlin",
        policy=Policy(ambiguous="later"),
    )
    report = verify(s, [], u(2026, 10, 24), u(2026, 10, 27))
    assert [f.utc for f in report.simulation.firings] == [u(2026, 10, 24, 0, 30)]
    assert report.simulation.skipped == []


def test_f010_schedule_dict_roundtrip_preserves_until_utc() -> None:
    s = Schedule.from_rrule(
        "FREQ=DAILY;UNTIL=20261025T003000Z",
        "2026-10-24T02:30",
        "Europe/Berlin",
        policy=Policy(ambiguous="both"),
    )
    clone = Schedule.from_dict(s.to_dict())
    assert clone.until_utc == s.until_utc
    assert [f.utc for f in clone.fire(u(2026, 10, 24), u(2026, 10, 27))] == [
        f.utc for f in s.fire(u(2026, 10, 24), u(2026, 10, 27))
    ]


# -- F-011: bad dates and huge --months exit 2 --------------------------------
def test_f011_bad_dates_and_months_exit_2(capsys) -> None:
    assert main(["check", "--cron", "0 0 * * *", "--from", "not-a-date"]) == 2
    assert "wallclock:" in capsys.readouterr().err
    assert main(["check", "--cron", "0 0 * * *", "--from", "2026-01-01", "--to", "2026-13-01"]) == 2
    assert "wallclock:" in capsys.readouterr().err
    assert main(["check", "--cron", "0 0 * * *", "--from", "2026-01-01", "--months", "100000"]) == 2
    assert "wallclock:" in capsys.readouterr().err


def test_f011_add_months_clamps_with_monthrange() -> None:
    assert _add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert _add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert _add_months(date(2026, 3, 31), -1) == date(2026, 2, 28)


# -- F-012: malformed configs and unwritable outputs exit 2 -------------------
def test_f012_bad_specs_and_policy_exit_2(capsys) -> None:
    assert main(["check", "--spec", "[1,2]", "--from", "2026-01-01", "--to", "2026-02-01"]) == 2
    assert "wallclock:" in capsys.readouterr().err
    spec = json.dumps(
        {"schedule": {"cron": "0 0 * * *", "timezone": "UTC", "policy": [1, 2]}}
    )
    assert main(["check", "--spec", spec, "--from", "2026-01-01", "--to", "2026-02-01"]) == 2
    assert "wallclock:" in capsys.readouterr().err


def test_f012_bad_yaml_directory_config_and_bad_out_exit_2(tmp_path, capsys) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("schedule: [unclosed\n", encoding="utf-8")
    assert main(["check", "--config", str(bad)]) == 2
    assert "wallclock:" in capsys.readouterr().err
    assert main(["check", "--config", str(tmp_path)]) == 2
    assert "wallclock:" in capsys.readouterr().err
    missing_out = tmp_path / "missing" / "report.txt"
    assert main(
        ["check", "--cron", "0 12 * * *", "--tz", "UTC", "--from", "2026-01-01",
         "--to", "2026-02-01", "--out", str(missing_out)]
    ) == 2
    assert "wallclock:" in capsys.readouterr().err


# -- F-013: repairs are part of the structured report and --out --------------
def test_f013_check_json_repair_is_valid_json(capsys) -> None:
    code = main(
        ["check", "--cron", "30 2 * * *", "--tz", "Europe/Berlin",
         "--from", "2026-03-01", "--to", "2026-04-01", "--min-per-day", "1",
         "--format", "json", "--repair"]
    )
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["repairs"]
    assert all("description" in r and "schedule" in r for r in payload["repairs"])


def test_f013_check_repair_out_captures_everything(tmp_path, capsys) -> None:
    target = tmp_path / "check.json"
    code = main(
        ["check", "--cron", "30 2 * * *", "--tz", "Europe/Berlin",
         "--from", "2026-03-01", "--to", "2026-04-01", "--min-per-day", "1",
         "--format", "json", "--repair", "--out", str(target)]
    )
    assert code == 1
    assert capsys.readouterr().out == ""
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["repairs"]


def test_f013_repair_out_captures_repairs(tmp_path, capsys) -> None:
    target = tmp_path / "repair.txt"
    code = main(
        ["repair", "--cron", "30 2 * * *", "--tz", "Europe/Berlin",
         "--from", "2026-03-01", "--to", "2026-04-01", "--min-per-day", "1",
         "--out", str(target)]
    )
    assert code == 1
    assert capsys.readouterr().out == ""
    text = target.read_text(encoding="utf-8")
    assert "verified repairs" in text


def test_f013_html_repair_section_is_rendered() -> None:
    s = Schedule.from_cron("30 2 * * *", "Europe/Berlin")
    lo, hi = u(2026, 3, 1), u(2026, 4, 1)
    report = verify(s, [{"min_per_day": 1}], lo, hi)
    report.repairs = repair(s, [{"min_per_day": 1}], lo, hi)
    html = render_html(report)
    assert "<h2>Repairs</h2>" in html
    assert "verified repairs" in html


# -- F-014: diff matches duplicate UTC instants by count ----------------------
def test_f014_diff_keeps_extra_firing_at_duplicate_instant() -> None:
    a = Schedule.from_cron("30 3 * * *", "Europe/Berlin")
    b = Schedule.from_cron("30 2,3 * * *", "Europe/Berlin", policy=Policy(gap="shift_forward"))
    d = diff(a, b, u(2026, 3, 28), u(2026, 3, 31))
    assert len(d.common) == 3
    assert len(d.moved) == 0
    assert len(d.removed) == 0
    assert len(d.added) == 3
    assert len(b.fire(u(2026, 3, 28), u(2026, 3, 31))) == 6


# -- F-015: fire_all passes its limit through to fire() -----------------------
def test_f015_fire_all_enforces_limit_immediately() -> None:
    s = Schedule.from_cron("* * * * *", "UTC")
    with pytest.raises(HorizonError, match="more than 1,000 runs"):
        s.fire_all(u(2026, 1, 1), u(2027, 1, 1), limit=1000)


# -- F-016: transition scan is not silently truncated at 40 years -------------
def test_f016_transitions_cover_more_than_40_years() -> None:
    z = get_zone("Europe/Berlin")
    ts = z.transitions(u(2000, 1, 1), u(2100, 1, 1))
    assert len(ts) > 80
    assert ts[-1].at.year >= 2099


def test_f016_transitions_reject_excessive_span() -> None:
    z = get_zone("Europe/Berlin")
    with pytest.raises(HorizonError):
        z.transitions(u(2000, 1, 1), u(2500, 1, 1))


# -- F-017: tzdata_version finds the pip tzdata package -----------------------
def test_f017_tzdata_version_is_reported_when_tzdata_installed() -> None:
    v = tzdata_version()
    if importlib.util.find_spec("tzdata") is not None:
        assert v is not None
        assert re.fullmatch(r"\d{4}[a-z]+", v), v


# -- F-018: Cron.describe emits five single-token fields ----------------------
@pytest.mark.parametrize(
    "expr,expected",
    [
        ("* * * * *", "cron * * * * *"),
        ("30 2 * * *", "cron 30 2 * * *"),
        ("0,1,2,3,4,5,6,7,8 * * * *", "cron 0-8 * * * *"),
        ("0 0 * jan,MAr mon-Fri", "cron 0 0 * 1,3 1-5"),
        ("0 0 * * 7", "cron 0 0 * * 0"),
    ],
)
def test_f018_cron_describe_is_a_valid_five_field_expression(expr: str, expected: str) -> None:
    described = parse_cron(expr).describe()
    assert described == expected
    assert len(described.split()) == 6  # "cron" + five fields


# -- F-019: cached transitions cannot be mutated by callers -------------------
def test_f019_transitions_cache_is_isolated() -> None:
    z = get_zone("Europe/Berlin")
    first = z.transitions(u(2026, 1, 1), u(2027, 1, 1))
    first.append("junk")
    second = z.transitions(u(2026, 1, 1), u(2027, 1, 1))
    assert len(second) == 2
    assert all(isinstance(t, Transition) for t in second)


# -- F-020: parse_duration validates numeric inputs ---------------------------
@pytest.mark.parametrize(
    "value",
    [-5, float("nan"), float("inf"), float("-inf"), True, timedelta(seconds=-1)],
)
def test_f020_parse_duration_rejects_invalid_numbers(value) -> None:
    with pytest.raises(SpecError):
        parse_duration(value)


# -- F-021: cron star flag checks every comma-separated item ------------------
def test_f021_cron_star_flag_checks_any_list_item() -> None:
    c = parse_cron("0 0 1,* * 1")
    assert c.dom_star
    assert not c.or_semantics()
    assert c.day_matches(date(2026, 6, 8))  # Monday
    assert not c.day_matches(date(2026, 6, 2))  # Tuesday, DOM matches but DOW does not


# -- F-022: HTML panel headers escape zone.name -------------------------------
def _fake_zone(name: str) -> Zone:
    z = Zone("UTC")
    z.name = name
    return z


def test_f022_html_escapes_zone_name_in_overview_panel() -> None:
    z = _fake_zone("<script>alert(1)</script>")
    s = Schedule(kind="cron", zone=z, cron=parse_cron("0 12 * * *"))
    sim = Simulation(s, u(2026, 1, 1), u(2026, 1, 5), [], [], 0, [])
    html = render_html(Report(sim, [], []))
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_f022_html_escapes_zone_name_in_timeline_panel() -> None:
    z = _fake_zone("<script>alert(1)</script>")
    s = Schedule(kind="cron", zone=z, cron=parse_cron("0 12 * * *"))
    tr = Transition(u(2026, 3, 29, 1), timedelta(hours=1), timedelta(hours=2))
    sim = Simulation(s, u(2026, 3, 1), u(2026, 4, 1), [], [], 0, [tr])
    html = render_html(Report(sim, [], []))
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


# -- F-023: ICS text escaping normalizes carriage returns ---------------------
def test_f023_ics_escapes_carriage_returns() -> None:
    s = Schedule.from_cron("0 12 * * *", "UTC")
    firings = s.fire(u(2026, 3, 1), u(2026, 3, 2))
    ics = render_ics(firings, s, name="x\r\nX-EVIL:1", now=u(2026, 1, 1))
    assert "\r" not in ics.replace("\r\n", "")
    assert "\\nX-EVIL:1" in ics


# -- F-024: markdown cells escape HTML metacharacters -------------------------
def test_f024_markdown_escapes_html_in_findings() -> None:
    s = Schedule.from_rrule("FREQ=DAILY", "2026-01-05T09:00", "UTC")
    report = verify(s, [], u(2026, 1, 1), u(2026, 1, 10))
    report.findings.append(Finding("xss", "warning", "<script>alert(1)</script>"))
    text = render_markdown(report)
    assert "<script>" not in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text


# -- Adjacent fixes: F-029, F-032, F-033, F-034 --------------------------------
def test_f029_yearly_byday_without_bymonth_is_not_duplicated() -> None:
    rule = parse_rrule("FREQ=YEARLY;BYDAY=MO;COUNT=3", datetime(2026, 1, 5, 9, 30))
    assert rule.take(datetime(2026, 2, 1)) == [
        datetime(2026, 1, 5, 9, 30),
        datetime(2026, 1, 12, 9, 30),
        datetime(2026, 1, 19, 9, 30),
    ]


def test_f032_transitions_are_half_open_at_hi() -> None:
    z = get_zone("Europe/Berlin")
    assert z.transitions(u(2026, 1, 1), u(2026, 3, 29, 1)) == []
    assert [t.at for t in z.transitions(u(2026, 1, 1), u(2026, 3, 29, 1, 0, 1))] == [
        u(2026, 3, 29, 1)
    ]


def test_f033_whitespace_around_until_z_is_accepted() -> None:
    s = Schedule.from_rrule("FREQ=DAILY;UNTIL = 20260101T000000Z", "2025-12-31T09:00", "UTC")
    assert s.until_utc == u(2026, 1, 1, 0, 0)
    assert [f.utc for f in s.fire(u(2025, 12, 31), u(2026, 1, 3))] == [u(2025, 12, 31, 9)]


def test_f034_negative_sim_limit_exits_2(capsys) -> None:
    code = main(
        ["sim", "--cron", "0 12 * * *", "--from", "2026-01-01", "--to", "2026-01-05",
         "--limit", "-1"]
    )
    assert code == 2
    assert "--limit" in capsys.readouterr().err
