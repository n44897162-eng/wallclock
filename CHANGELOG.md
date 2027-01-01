# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project aims at
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Vixie cron shortcut macro handling and validation in `wallclock/cron.py`
  (`@yearly`, `@annually`, `@monthly`, `@weekly`, `@daily`, `@midnight`,
  `@hourly`, case-insensitive and whitespace-trimmed), with an explicit
  `SpecError` explaining why `@reboot` is rejected (event-driven rather than
  wall-clock scheduled) and full CLI/unit test coverage across `check`, `diff`,
  and `repair`.
- `wallclock/parsing.py` for duration and local time-range parsing/formatting
  (`parse_duration`, `format_duration`, `parse_time_range`, `parse_local_window`),
  re-exported from `wallclock/verify.py` for full backward compatibility.
- `[project.urls]` (`Homepage`, `Repository`, `Issues`, `Changelog`) in
  `pyproject.toml` for PyPI readiness.

### Changed

- Modularized `wallclock/verify.py` by extracting duration and time-range
  parsing/formatting helpers into `wallclock/parsing.py` and cleaning up
  internal imports across the package.

### Fixed

- Reconciled README test-count drift so all sections match the live `pytest`
  suite, and documented Vixie cron macro support in `README.md`.

## [0.2.0] - 2026-11-21

### Added

- **New contracts**: `min_per_week` / `max_per_week` (ISO weeks; partial weeks at
  a window edge or outside a finite rule are not judged) and `forbidden_window`
  (no run may land inside a local time range; the range may cross midnight).
- **Contract-aware `diff`**: the same checker judges both sides, so a change is
  reported as `improved` / `regressed` / `unchanged-pass` / `both-fail` instead
  of only as a list of moved runs. `--fail-on regression|error` makes it a CI gate.
- **`--fail-on` for `check`**: `error` (default), `warning`, or `never`.
- **`scan` accepts contracts** and ranks zones by contract violations, showing
  the first witness per zone; `--fail-on error` for CI.
- **`wallclock explain <code>`**: one entry per contract and finding, with a
  runnable example; `--list` and `--format json` for tooling.
- **`--format markdown`** for `check`: a compact table meant to be pasted into a
  pull request.
- `demo` writes an `.ics` of the flagship case next to the HTML pages.

### Changed

- Dropped occurrences are now grouped per DST gap: one finding with a count
  (`60 consecutive occurrences disappeared`) instead of 60 identical findings.
- Windows that would produce more than 1.5M runs are refused with a clear error
  instead of silently consuming memory.

### Fixed

- `min_per_day` no longer flags local dates before `DTSTART` or after a finite
  rule's `UNTIL`/`COUNT` was exhausted.
- Packaging: `tzdata` is declared for Windows (no system zoneinfo) and PyYAML
  for the YAML-config test; CI installs both and now also runs on Windows.
- The CI workflow uses current action versions; the README advertises the
  accurate test count and documents every optional extra.

## [0.1.0] - 2026-11-21

- Initial release: exact timezone resolution, Vixie cron, RFC 5545 RRULE subset,
  exhaustive contract verification (`max_gap`, `local_window`, per-day counts,
  `max_drift`), structural anomalies with witnesses, semantic diff, verified
  repair synthesis, text/JSON/HTML reports, `.ics` export, zone scan.
