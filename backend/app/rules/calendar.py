"""Time helpers for San Francisco parking rules.

Holidays follow the SFMTA Street Parking Enforcement Calendar (sfmta.com, checked Nov 26, 2026):
- FULL holidays  (New Year's Day, Thanksgiving, Christmas): meters, nightly sweeping and all
  "other programs" are NOT enforced.
- PARTIAL holidays (the other 9): meters and nightly sweeping (12am-6am) ARE enforced; the
  "other programs" are not: RPP time limits, general time limits, weekday daytime sweeping
  (6am-2pm), commuter tow-away zones, unmetered yellow/green zones.
- Safety rules (no stopping, no parking, red and blue zones) are always enforced.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

SF_TZ = ZoneInfo("America/Los_Angeles")

FULL = "full"
PARTIAL = "partial"

DAY_ABBR = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


# ------------------------------------------------------------------ holidays
def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """n-th (1-based) weekday of a month; n=-1 means the last one."""
    if n > 0:
        d = date(year, month, 1)
        d += timedelta(days=(weekday - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    d = nxt - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    """Saturday holidays are observed Friday, Sunday holidays Monday."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def sfmta_holidays(year: int) -> dict[date, tuple[str, str]]:
    """{date: (name, FULL|PARTIAL)} for a year. Matches SFMTA's published 2026 calendar."""
    thanksgiving = _nth_weekday(year, 11, 3, 4)
    h = {
        _observed(date(year, 1, 1)): ("New Year's Day", FULL),
        _nth_weekday(year, 1, 0, 3): ("Martin Luther King Jr. Day", PARTIAL),
        _nth_weekday(year, 2, 0, 3): ("Presidents' Day", PARTIAL),
        _nth_weekday(year, 5, 0, -1): ("Memorial Day", PARTIAL),
        _observed(date(year, 6, 19)): ("Juneteenth", PARTIAL),
        _observed(date(year, 7, 4)): ("Independence Day", PARTIAL),
        _nth_weekday(year, 9, 0, 1): ("Labor Day", PARTIAL),
        _nth_weekday(year, 10, 0, 2): ("Indigenous Peoples Day", PARTIAL),
        _observed(date(year, 11, 11)): ("Veterans Day", PARTIAL),
        thanksgiving: ("Thanksgiving Day", FULL),
        thanksgiving + timedelta(days=1): ("Day After Thanksgiving", PARTIAL),
        _observed(date(year, 12, 25)): ("Christmas Day", FULL),
    }
    return h


def holiday(d: date) -> tuple[str, str] | None:
    """(name, kind) if d is an SFMTA holiday, else None."""
    return sfmta_holidays(d.year).get(d)


# ------------------------------------------------------------------ calendar math
def week_of_month(d: date) -> int:
    """Which occurrence of its weekday d is in the month: 1st Tuesday -> 1 ... 5th -> 5."""
    return (d.day - 1) // 7 + 1


def now_sf() -> datetime:
    return datetime.now(SF_TZ)


def to_sf(dt: datetime) -> datetime:
    """Interpret naive datetimes as SF local time; convert aware ones to SF."""
    return dt.replace(tzinfo=SF_TZ) if dt.tzinfo is None else dt.astimezone(SF_TZ)


def at_minutes(d: date, minutes: int) -> datetime:
    """date + minutes after midnight (0..1440, 1440 = next midnight) as an SF datetime."""
    return datetime.combine(d, time(0), tzinfo=SF_TZ) + timedelta(minutes=minutes)


_DAY_TOKENS = {
    "m": 0, "mo": 0, "mon": 0, "tu": 1, "tue": 1, "tues": 1, "w": 2, "we": 2, "wed": 2,
    "th": 3, "thu": 3, "thur": 3, "thurs": 3, "f": 4, "fr": 4, "fri": 4,
    "sa": 5, "sat": 5, "s": 5, "su": 6, "sun": 6,
}


def parse_days(text: str | None) -> set[int] | None:
    """Regulation `days` -> set of weekday numbers (Mon=0).

    Seen in hi6h-neyh: 'M-F', 'M-Sa', 'M-Su', 'M-S', 'M, TH', 'm-f', 'M-SU', 'Sa', and empty.
    'M-S' is read as Monday-Saturday. Returns None for empty/unknown (caller decides).
    """
    if not text or not text.strip():
        return None
    out: set[int] = set()
    for part in text.replace(";", ",").split(","):
        part = part.strip().lower().rstrip(".")
        if not part:
            continue
        if "-" in part:
            a, b = (p.strip() for p in part.split("-", 1))
            if a not in _DAY_TOKENS or b not in _DAY_TOKENS:
                return None
            start, end = _DAY_TOKENS[a], _DAY_TOKENS[b]
            i = start
            while True:
                out.add(i)
                if i == end:
                    break
                i = (i + 1) % 7
        elif part in _DAY_TOKENS:
            out.add(_DAY_TOKENS[part])
        else:
            return None
    return out or None


# ------------------------------------------------------------------ human text
def clock(dt: datetime) -> str:
    """'6:00 AM', '12:30 PM' (portable, no %-I)."""
    h = dt.hour % 12 or 12
    return f"{h}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"


def when_text(dt: datetime, now: datetime) -> str:
    """Time relative to now: '6:00 PM today', '6:00 AM tomorrow (Wed)', '8:00 AM Sat', 'Tue Dec 8, 6:00 AM'."""
    dt, now = to_sf(dt), to_sf(now)
    days = (dt.date() - now.date()).days
    if days == 0:
        return f"{clock(dt)} today"
    if days == 1:
        return f"{clock(dt)} tomorrow ({DAY_ABBR[dt.weekday()]})"
    if 1 < days < 7:
        return f"{clock(dt)} {DAY_ABBR[dt.weekday()]} ({dt.strftime('%b')} {dt.day})"
    return f"{DAY_ABBR[dt.weekday()]} {dt.strftime('%b')} {dt.day}, {clock(dt)}"


def span_text(start: datetime, end: datetime) -> str:
    """'Wed 6:00-8:00 AM' or 'Mon 10:00 PM-2:00 AM'."""
    s, e = to_sf(start), to_sf(end)
    day = DAY_ABBR[s.weekday()]
    cs, ce = clock(s), clock(e)
    if cs[-2:] == ce[-2:] and (e - s) < timedelta(hours=12):
        return f"{day} {cs[:-3]}-{ce}"
    return f"{day} {cs}-{ce}"


def money(x: float) -> str:
    return f"${x:,.2f}"


def duration_text(minutes: int) -> str:
    if minutes % 60 == 0:
        h = minutes // 60
        return f"{h} hour" + ("s" if h != 1 else "")
    if minutes < 60:
        return f"{minutes} minutes"
    return f"{minutes // 60} h {minutes % 60} min"
