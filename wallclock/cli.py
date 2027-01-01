"""Command line interface.

Subcommands:

    wallclock check    schedule + contracts -> verdict (text / json / html)
    wallclock sim      schedule -> the actual firing list (optionally .ics)
    wallclock diff     two schedules -> what changes over a window
    wallclock repair   schedule + contracts -> verified fixes
    wallclock zones    offset transitions for a zone
    wallclock demo     the built-in tour of surprising cases

Exit codes: 0 = contracts hold, 1 = a contract is violated, 2 = bad input.
"""

from __future__ import annotations

import argparse
import calendar
import json
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from . import __version__
from .diff import diff as diff_schedules
from .errors import WallclockError
from .parsing import format_duration, parse_duration
from .repair import repair as repair_schedule
from .report import render_html, render_ics, render_json, render_markdown, render_text
from .schedule import Schedule
from .tz import AMBIGUOUS_POLICIES, GAP_POLICIES, UTC, Policy, format_offset, get_zone, list_zones
from .verify import horizon, parse_contract, simulate, verify

CONFIG_SUFFIXES = (".yaml", ".yml", ".json")

#: a broad but fast default for `wallclock scan`
MAJOR_ZONES = [
    "UTC", "Europe/London", "Europe/Dublin", "Europe/Lisbon", "Europe/Paris",
    "Europe/Berlin", "Europe/Madrid", "Europe/Rome", "Europe/Amsterdam",
    "Europe/Stockholm", "Europe/Warsaw", "Europe/Athens", "Europe/Helsinki",
    "Europe/Kyiv", "Europe/Istanbul", "Europe/Moscow", "Africa/Cairo",
    "Africa/Lagos", "Africa/Johannesburg", "Africa/Nairobi", "Asia/Jerusalem",
    "Asia/Dubai", "Asia/Karachi", "Asia/Kolkata", "Asia/Kathmandu", "Asia/Dhaka",
    "Asia/Bangkok", "Asia/Shanghai", "Asia/Hong_Kong", "Asia/Singapore",
    "Asia/Tokyo", "Asia/Seoul", "Australia/Perth", "Australia/Adelaide",
    "Australia/Brisbane", "Australia/Sydney", "Australia/Lord_Howe",
    "Pacific/Auckland", "Pacific/Chatham", "Pacific/Apia", "Pacific/Honolulu",
    "America/Anchorage", "America/Los_Angeles", "America/Denver",
    "America/Chicago", "America/New_York", "America/St_Johns",
    "America/Sao_Paulo", "America/Argentina/Buenos_Aires", "America/Santiago",
]


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="wallclock",
        description="Temporal-contract verification for scheduled jobs: exact wall-clock "
        "simulation, exhaustive proofs over a window, counterexample witnesses, repair.",
    )
    p.add_argument("--version", action="version", version=f"wallclock {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    sch = argparse.ArgumentParser(add_help=False)
    sch.add_argument("--cron", help="5-field cron expression or Vixie macro (@daily, @hourly, ...)")
    sch.add_argument("--rrule", help="RFC 5545 RRULE (strict subset)")
    sch.add_argument("--dtstart", help="RRULE anchor, ISO 8601 wall clock")
    sch.add_argument("--tz", default="UTC", help="IANA timezone (default UTC)")
    sch.add_argument("--gap", choices=GAP_POLICIES, default="skip",
                     help="what to do when the wall-clock time does not exist")
    sch.add_argument("--ambiguous", choices=AMBIGUOUS_POLICIES, default="earlier",
                     help="what to do when the wall-clock time exists twice")
    sch.add_argument("--anchor", choices=("local", "utc"), default="local",
                     help="anchor the recurrence in local time or in UTC")

    win = argparse.ArgumentParser(add_help=False)
    win.add_argument("--from", dest="from_", help="window start (date or ISO datetime, local to --tz)")
    win.add_argument("--to", dest="to", help="window end (date or ISO datetime)")
    win.add_argument("--months", type=int, default=12, help="window length when --to is omitted")

    cflags = argparse.ArgumentParser(add_help=False)
    cflags.add_argument("--max-gap", help="e.g. 26h")
    cflags.add_argument("--local-window", help="e.g. 08:00-10:00")
    cflags.add_argument("--forbidden-window", help="e.g. 22:00-06:00 (may cross midnight)")
    cflags.add_argument("--min-per-day", type=int)
    cflags.add_argument("--max-per-day", type=int)
    cflags.add_argument("--min-per-week", type=int)
    cflags.add_argument("--max-per-week", type=int)
    cflags.add_argument("--max-drift", help="e.g. 0s")
    cflags.add_argument("--contract", action="append", default=[],
                        help="extra contract as key=value (repeatable)")
    con = argparse.ArgumentParser(add_help=False, parents=[cflags])
    con.add_argument("--config", help="YAML/JSON file with schedule/contracts/window")
    con.add_argument("--spec", help="inline JSON with schedule/contracts/window")

    out = argparse.ArgumentParser(add_help=False)
    out.add_argument("--format", choices=("text", "json", "html", "markdown"), default="text")
    out.add_argument("--out", help="write the report to a file instead of stdout")
    out.add_argument("--ics", help="also write the firings as an .ics calendar")

    c = sub.add_parser("check", parents=[sch, win, con, out], help="verify contracts over a window")
    c.add_argument("--repair", action="store_true", help="also propose verified fixes")
    c.add_argument("--fail-on", choices=("error", "warning", "never"), default="error",
                   help="exit 1 on errors (default), on warnings too, or never")
    c.set_defaults(func=cmd_check)

    s = sub.add_parser("sim", parents=[sch, win, out], help="list the actual runs")
    s.add_argument("--limit", type=int, default=50)
    s.set_defaults(func=cmd_sim)

    d = sub.add_parser("diff", parents=[win, cflags], help="semantic diff of two schedules")
    d.add_argument("--a-cron")
    d.add_argument("--a-rrule")
    d.add_argument("--a-dtstart")
    d.add_argument("--b-cron")
    d.add_argument("--b-rrule")
    d.add_argument("--b-dtstart")
    d.add_argument("--tz", default="UTC")
    d.add_argument("--gap", choices=GAP_POLICIES, default="skip")
    d.add_argument("--ambiguous", choices=AMBIGUOUS_POLICIES, default="earlier")
    d.add_argument("--tolerance", default="3h", help="pairing window for 'moved' runs")
    d.add_argument("--fail-on", choices=("none", "error", "regression"), default="none",
                   help="exit 1 when the new schedule violates a contract, or when it regresses")
    d.add_argument("--format", choices=("text", "json"), default="text")
    d.add_argument("--out")
    d.set_defaults(func=cmd_diff)

    r = sub.add_parser("repair", parents=[sch, win, con], help="synthesize verified fixes")
    r.add_argument("--format", choices=("text", "json"), default="text")
    r.add_argument("--out")
    r.set_defaults(func=cmd_repair)

    z = sub.add_parser("zones", help="offset transitions for a zone")
    z.add_argument("--list", action="store_true", help="list known zone names")
    z.add_argument("--zone", default="UTC")
    z.add_argument("--from", dest="from_")
    z.add_argument("--to")
    z.add_argument("--months", type=int, default=12)
    z.add_argument("--out")
    z.set_defaults(func=cmd_zones)

    sc = sub.add_parser("scan", parents=[sch, win, cflags], help="which timezones break this schedule?")
    sc.add_argument("--all", action="store_true", help="scan all 599 zones instead of ~50 major ones")
    sc.add_argument("--fail-on", choices=("error", "never"), default="never",
                   help="exit 1 if any scanned zone violates a contract")
    sc.add_argument("--format", choices=("text", "json"), default="text")
    sc.add_argument("--out")
    sc.set_defaults(func=cmd_scan)

    ex = sub.add_parser("explain", help="explain a contract or finding code")
    ex.add_argument("code", nargs="?", help="e.g. max_gap or skipped_occurrence")
    ex.add_argument("--list", action="store_true", help="list every code")
    ex.add_argument("--format", choices=("text", "json"), default="text")
    ex.add_argument("--out")
    ex.set_defaults(func=cmd_explain)

    dm = sub.add_parser("demo", help="run the built-in tour")
    dm.add_argument("--out", help="directory for the HTML tour (index.html + one page per case)")
    dm.add_argument("--json", action="store_true", help="emit the tour as JSON")
    dm.set_defaults(func=cmd_demo)
    return p


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------
def cmd_check(args: argparse.Namespace) -> int:
    config = _load_config(args)
    schedule = _schedule_from(config.get("schedule"), args)
    lo, hi = _window(args, schedule.zone.name, config.get("window"))
    contracts = _contracts_from(args, config.get("contracts"))
    report = verify(schedule, contracts, lo, hi)
    if getattr(args, "repair", False) and not report.ok:
        report.repairs = repair_schedule(schedule, contracts, lo, hi)
    _emit_report(report, args)
    return _exit_for(report, getattr(args, "fail_on", "error"))


def cmd_sim(args: argparse.Namespace) -> int:
    if args.limit < 0:
        raise WallclockError("--limit must be >= 0")
    schedule = _schedule_from(None, args)
    lo, hi = _window(args, schedule.zone.name, None)
    firings = schedule.fire(lo, hi, limit=1_000_000)
    if args.ics:
        _write(render_ics(firings, schedule, name="wallclock", limit=5000), args.ics)
    if args.format == "json":
        payload = {
            "schedule": schedule.describe(),
            "window": {"from": lo.isoformat(), "to": hi.isoformat()},
            "count": len(firings),
            "firings": [
                {"utc": f.utc.isoformat(), "local": f.effective_local.isoformat(),
                 "kind": f.kind, "drift_seconds": int(f.drift.total_seconds())}
                for f in firings[: args.limit]
            ],
        }
        text = json.dumps(payload, indent=2, ensure_ascii=False)
    else:
        lines = [
            f"schedule: {schedule.describe()}",
            f"window  : {_iso(lo)} .. {_iso(hi)}",
            f"runs    : {len(firings)}",
            "",
        ]
        for f in firings[: args.limit]:
            mark = "" if f.kind == "normal" else f"  [{f.kind}]"
            lines.append(f"{_iso(f.utc):20s}  {f.effective_local:%Y-%m-%d %H:%M} local{mark}")
        if len(firings) > args.limit:
            lines.append(f"... {len(firings) - args.limit} more (use --limit)")
        text = "\n".join(lines)
    _write(text + ("\n" if not text.endswith("\n") else ""), args.out)
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    policy = Policy(gap=args.gap, ambiguous=args.ambiguous)
    a = _build_schedule(args.a_cron, args.a_rrule, args.a_dtstart, args.tz, policy, "local", "a")
    b = _build_schedule(args.b_cron, args.b_rrule, args.b_dtstart, args.tz, policy, "local", "b")
    lo, hi = _window(args, args.tz, None)
    contracts = _contracts_from(args, None)
    result = diff_schedules(a, b, lo, hi, tolerance=parse_duration(args.tolerance),
                            contracts=contracts)
    if args.format == "json":
        text = json.dumps(result.to_dict(), indent=2, ensure_ascii=False)
    else:
        lines = [
            f"a: {a.describe()}",
            f"b: {b.describe()}",
            f"window: {_iso(lo)} .. {_iso(hi)}",
        ]
        if result.contracts:
            lines.append("contracts: " + "; ".join(c.describe() for c in result.contracts))
            assert result.report_a is not None and result.report_b is not None
            lines.append(
                f"verdict: {result.verdict} "
                f"(a {'PASS' if result.report_a.ok else 'FAIL'} -> "
                f"b {'PASS' if result.report_b.ok else 'FAIL'})"
            )
            for f in result.report_b.errors[:5]:
                lines.append(f"  still failing: {f.code}: {f.message}")
        lines += ["", result.summary()]
        for x, y in result.moved[:10]:
            lines.append(f"  moved  {_iso(x.utc)} -> {_iso(y.utc)}  ({format_duration(y.utc - x.utc)})")
        for f in result.added[:10]:
            lines.append(f"  added  {_iso(f.utc)}  ({f.effective_local:%Y-%m-%d %H:%M} local)")
        for f in result.removed[:10]:
            lines.append(f"  removed {_iso(f.utc)}")
        text = "\n".join(lines)
    _write(text + "\n", args.out)
    return _diff_exit(args, result)


def cmd_repair(args: argparse.Namespace) -> int:
    config = _load_config(args)
    schedule = _schedule_from(config.get("schedule"), args)
    lo, hi = _window(args, schedule.zone.name, config.get("window"))
    contracts = _contracts_from(args, config.get("contracts"))
    base = verify(schedule, contracts, lo, hi)
    fixes = repair_schedule(schedule, contracts, lo, hi)
    if args.format == "json":
        payload = {
            "original": {k: v for k, v in base.to_dict().items() if k != "repairs"},
            "candidates": [f.to_dict() for f in fixes],
        }
        _write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", args.out)
        return 0 if base.ok else 1
    base.repairs = fixes
    _emit_report(base, args)
    return 0 if base.ok else 1


def cmd_zones(args: argparse.Namespace) -> int:
    if args.list:
        names = list_zones()
        _write("\n".join(names) + "\n", args.out)
        return 0
    zone = get_zone(args.zone)
    lo, hi = _window(args, args.zone, None)
    transitions = zone.transitions(lo, hi)
    lines = [f"{zone.name}: {len(transitions)} offset change(s)", ""]
    for tr in transitions:
        lines.append(
            f"  {_iso(tr.at)}  local {zone.wall(tr.at):%Y-%m-%d %H:%M}  "
            f"{format_offset(tr.before)} -> {format_offset(tr.after)}  "
            f"({format_duration(tr.gap)} gap/repeat)"
        )
    _write("\n".join(lines) + "\n", args.out)
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    zones = list_zones() if args.all else MAJOR_ZONES
    lo, hi = _window(args, "UTC", None)
    contracts = _contracts_from(args, None)
    rows = []
    for name in zones:
        try:
            schedule = _build_schedule(args.cron, args.rrule, args.dtstart, name,
                                       _policy(args), args.anchor, "scan")
        except WallclockError:
            continue
        sim = simulate(schedule, lo, hi)
        violations = 0
        first = None
        for contract in contracts:
            found = contract.check(sim)
            violations += len(found)
            if first is None and found:
                first = found[0].message
        if sim.skipped or violations:
            rows.append(
                {
                    "zone": name,
                    "runs": len(sim.firings),
                    "skipped": len(sim.skipped),
                    "violations": violations,
                    "first": first,
                }
            )
    rows.sort(key=lambda row: (-row["violations"], -row["skipped"], row["zone"]))
    if args.format == "json":
        payload = {
            "window": {"from": _iso(lo), "to": _iso(hi)},
            "scanned": len(zones),
            "affected": len(rows),
            "contracts": [c.describe() for c in contracts],
            "zones": rows,
        }
        _write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", args.out)
        return 1 if args.fail_on == "error" and any(r["violations"] for r in rows) else 0
    lines = [
        f"scanned {len(zones)} zones, {_iso(lo)} .. {_iso(hi)}",
        f"{len(rows)} zone(s) affected",
        "",
    ]
    for row in rows:
        lines.append(
            f"  {row['zone']:28s} {row['skipped']:3d} skipped   "
            f"{row['violations']:3d} violations   {row['runs']:5d} runs"
        )
        if row["first"]:
            lines.append(f"      {row['first'][:110]}")
    if not rows:
        lines.append("  this schedule survives every scanned timezone in the window")
    _write("\n".join(lines) + "\n", args.out)
    return 1 if args.fail_on == "error" and any(r["violations"] for r in rows) else 0


def cmd_explain(args: argparse.Namespace) -> int:
    from . import explain as explain_mod

    if args.format == "json":
        text = explain_mod.render_json(None if (args.list or not args.code) else args.code)
    elif args.list or not args.code:
        text = explain_mod.render_list()
    else:
        text = explain_mod.render(explain_mod.lookup(args.code))
    _write(text + "\n", args.out)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from .demo import run_demo

    return run_demo(out_dir=args.out, as_json=args.json)


# ---------------------------------------------------------------------------
# helpers: input
# ---------------------------------------------------------------------------
def _load_config(args: argparse.Namespace) -> dict:
    if getattr(args, "spec", None):
        try:
            loaded = json.loads(args.spec)
        except json.JSONDecodeError as exc:
            raise WallclockError(f"--spec is not valid JSON: {exc}") from None
        if not isinstance(loaded, dict):
            raise WallclockError("--spec must be a JSON object")
        return loaded
    path = getattr(args, "config", None)
    if not path:
        return {}
    p = Path(path)
    if not p.exists():
        raise WallclockError(f"config file not found: {path}")
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise WallclockError(f"cannot read config file {path}: {exc}") from None
    if p.suffix == ".json":
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError as exc:
            raise WallclockError(f"config file is not valid JSON: {exc}") from None
        if not isinstance(loaded, dict):
            raise WallclockError("config file must contain a JSON object")
        return loaded
    try:
        import yaml  # type: ignore
    except ImportError:
        raise WallclockError("YAML config needs PyYAML; use a .json config instead") from None
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise WallclockError(f"config file is not valid YAML: {exc}") from None
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise WallclockError("config file must contain a mapping")
    return loaded


def _schedule_from(config_spec: dict | None, args: argparse.Namespace) -> Schedule:
    if config_spec:
        schedule = Schedule.from_dict(config_spec)
        # explicit flags still win over the file
        if getattr(args, "cron", None) or getattr(args, "rrule", None):
            schedule = _build_schedule(args.cron, args.rrule, args.dtstart, args.tz,
                                       _policy(args), args.anchor, "schedule")
        return schedule
    return _build_schedule(args.cron, args.rrule, args.dtstart, args.tz, _policy(args), args.anchor, "schedule")


def _build_schedule(cron, rrule, dtstart, tz, policy, anchor, label) -> Schedule:
    if bool(cron) == bool(rrule):
        raise WallclockError(f"{label}: give exactly one of --cron or --rrule")
    if cron:
        return Schedule.from_cron(cron, tz, policy=policy, anchor=anchor)
    assert rrule is not None
    if not dtstart:
        raise WallclockError(f"{label}: --rrule needs --dtstart")
    return Schedule.from_rrule(rrule, dtstart, tz, policy=policy, anchor=anchor)


def _policy(args: argparse.Namespace) -> Policy:
    return Policy(gap=getattr(args, "gap", "skip"), ambiguous=getattr(args, "ambiguous", "earlier"))


def _window(args: argparse.Namespace, zone: str, config_window: dict | None) -> tuple[datetime, datetime]:
    if config_window is not None and not isinstance(config_window, dict):
        raise WallclockError("window must be a mapping with 'from' and/or 'to'")
    start = getattr(args, "from_", None) or (config_window or {}).get("from")
    end = getattr(args, "to", None) or (config_window or {}).get("to")
    months = getattr(args, "months", 12)
    if months is None:
        months = 12
    if isinstance(months, bool) or not isinstance(months, int) or not (1 <= months <= 1200):
        raise WallclockError("--months must be an integer between 1 and 1200")
    start = _text(start) if start else get_zone(zone).today().isoformat()
    if not end:
        try:
            start_date = date.fromisoformat(start[:10])
        except ValueError:
            raise WallclockError(
                f"bad window start {start!r} (use ISO 8601, e.g. 2026-01-01)"
            ) from None
        try:
            end = _add_months(start_date, months).isoformat()
        except (ValueError, OverflowError):
            raise WallclockError(
                f"window end out of range for start {start!r} and {months} months"
            ) from None
    return horizon(zone, start, _text(end))


def _text(value) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _add_months(day: date, months: int) -> date:
    year = day.year + (day.month - 1 + months) // 12
    month = (day.month - 1 + months) % 12 + 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last))


def _contracts_from(args: argparse.Namespace, config_contracts) -> list:
    out: list = []
    if config_contracts is not None:
        if not isinstance(config_contracts, list):
            raise WallclockError("contracts must be a list")
        out.extend(config_contracts)
    if getattr(args, "max_gap", None):
        out.append({"max_gap": args.max_gap})
    if getattr(args, "local_window", None):
        out.append({"local_window": args.local_window})
    if getattr(args, "forbidden_window", None):
        out.append({"forbidden_window": args.forbidden_window})
    if getattr(args, "min_per_day", None) is not None:
        out.append({"min_per_day": args.min_per_day})
    if getattr(args, "max_per_day", None) is not None:
        out.append({"max_per_day": args.max_per_day})
    if getattr(args, "min_per_week", None) is not None:
        out.append({"min_per_week": args.min_per_week})
    if getattr(args, "max_per_week", None) is not None:
        out.append({"max_per_week": args.max_per_week})
    if getattr(args, "max_drift", None):
        out.append({"max_drift": args.max_drift})
    for raw in getattr(args, "contract", []) or []:
        if "=" not in raw:
            raise WallclockError(f"--contract needs key=value, got {raw!r}")
        key, value = raw.split("=", 1)
        out.append({key.strip(): value.strip()})
    return [parse_contract(c) if isinstance(c, dict) else c for c in out]


# ---------------------------------------------------------------------------
# helpers: output
# ---------------------------------------------------------------------------
def _emit_report(report, args: argparse.Namespace) -> None:
    if args.format == "json":
        text = render_json(report)
    elif args.format == "html":
        text = render_html(report)
    elif args.format == "markdown":
        text = render_markdown(report)
    else:
        text = render_text(report)
    _write(text + "\n", args.out)
    if getattr(args, "ics", None):
        _write(render_ics(report.simulation.firings, report.schedule), args.ics)


def _exit_for(report, mode: str) -> int:
    if mode == "never":
        return 0
    if mode == "warning":
        return 1 if any(f.severity in ("warning", "error") for f in report.findings) else 0
    return 0 if report.ok else 1


def _diff_exit(args: argparse.Namespace, result) -> int:
    mode = getattr(args, "fail_on", "none")
    if mode == "none" or result.report_a is None or result.report_b is None:
        return 0
    if mode == "error":
        return 0 if result.report_b.ok else 1
    return 1 if (result.report_a.ok and not result.report_b.ok) else 0


def _write(text: str, path: str | None) -> None:
    if path:
        try:
            Path(path).write_text(text, encoding="utf-8")
        except OSError as exc:
            raise WallclockError(f"cannot write {path}: {exc}") from None
    else:
        sys.stdout.write(text)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except WallclockError as exc:
        print(f"wallclock: {exc}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as exc:
        print(f"wallclock: bad JSON: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"wallclock: {exc}", file=sys.stderr)
        return 2