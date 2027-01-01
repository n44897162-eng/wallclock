"""Duration and local time-range parsing and formatting."""

from __future__ import annotations

import math
import re
from datetime import time, timedelta

from .errors import SpecError

_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)([smhdwy])")
_UNIT_SECONDS: dict[str, int] = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 7 * 86400,
    "y": 365 * 86400,
}

__all__ = [
    "_DURATION_RE",
    "_UNIT_SECONDS",
    "format_duration",
    "parse_duration",
    "parse_local_window",
    "parse_time_range",
]


def parse_duration(text: str | int | float | timedelta) -> timedelta:
    """``26h``, ``1d2h``, ``90m``, ``45s`` ... -> timedelta."""
    if isinstance(text, timedelta):
        if text < timedelta(0):
            raise SpecError("duration must be >= 0")
        return text
    if isinstance(text, bool):
        raise SpecError(f"bad duration {text!r} (use e.g. 26h, 1d2h, 90m)")
    if isinstance(text, (int, float)):
        value = float(text)
        if not math.isfinite(value) or value < 0:
            raise SpecError(f"bad duration {text!r} (must be a finite number >= 0)")
        try:
            return timedelta(seconds=value)
        except (OverflowError, ValueError):
            raise SpecError(f"bad duration {text!r} (out of range)") from None
    raw = str(text).strip().lower().replace(" ", "")
    if not raw:
        raise SpecError("empty duration")
    pos = 0
    total = 0.0
    for m in _DURATION_RE.finditer(raw):
        if m.start() != pos:
            raise SpecError(f"bad duration {text!r} (use e.g. 26h, 1d2h, 90m)")
        total += float(m.group(1)) * _UNIT_SECONDS[m.group(2)]
        pos = m.end()
    if pos != len(raw):
        raise SpecError(f"bad duration {text!r} (use e.g. 26h, 1d2h, 90m)")
    try:
        return timedelta(seconds=total)
    except (OverflowError, ValueError):
        raise SpecError(f"bad duration {text!r} (out of range)") from None


def format_duration(delta: timedelta) -> str:
    """Format a timedelta compactly (e.g. ``1d2h``, ``1h30m``, ``45s``, ``0s``)."""
    total = int(round(delta.total_seconds()))
    sign = "-" if total < 0 else ""
    total = abs(total)
    if total == 0:
        return "0s"
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    parts = []
    if days >= 365:
        years, days = divmod(days, 365)
        parts.append(f"{years}y")
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if seconds and not days:
        parts.append(f"{seconds}s")
    return sign + "".join(parts)


def parse_time_range(text: str, allow_wrap: bool) -> tuple[time, time]:
    """Parse ``HH:MM-HH:MM`` into ``(start, end)`` local times."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*", text or "")
    if not m:
        raise SpecError(f"bad time range {text!r} (use HH:MM-HH:MM)")
    h1, m1, h2, m2 = (int(x) for x in m.groups())
    if not (0 <= h1 < 24 and 0 <= h2 < 24 and 0 <= m1 < 60 and 0 <= m2 < 60):
        raise SpecError(f"bad time range {text!r}")
    start, end = time(h1, m1), time(h2, m2)
    if start == end:
        raise SpecError(f"empty time range {text!r}")
    if not allow_wrap and start > end:
        raise SpecError("this window must not cross midnight (start must be before end)")
    return start, end


def parse_local_window(text: str) -> tuple[time, time]:
    """Parse a non-wrapping ``HH:MM-HH:MM`` local window."""
    try:
        return parse_time_range(text, allow_wrap=False)
    except SpecError as exc:
        raise SpecError(f"local_window: {exc}") from None
