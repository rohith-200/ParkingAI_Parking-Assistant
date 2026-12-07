"""Every city rule matched for a curb, as plain text for the app's 'All rules' list."""
from collections import defaultdict
from datetime import date

from app.rules.context import CurbContext

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
CAPS = {
    "grey": "regular meter", "gray": "regular meter", "green": "short-term meter",
    "yellow": "commercial vehicles only", "red": "commercial trucks only (6-wheel)",
    "black": "motorcycle meter", "purple": "accessible / special meter",
}
TYPES = {"OP": "Paid", "PRE": "Prepaid event", "FREE": "Free", "ALT": "Special use", "TOW": "Tow-away (no parking)"}


def _clock(mins: int | None) -> str:
    if mins is None:
        return "?"
    mins %= 1440
    h, m = divmod(mins, 60)
    return f"{h % 12 or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def _hour(h: int) -> str:
    return _clock(h * 60)


def _days(nums: set[int]) -> str:
    s = sorted(nums)
    if s == list(range(7)):
        return "Every day"
    if len(s) > 2 and s == list(range(s[0], s[-1] + 1)):
        return f"{DAYS[s[0]]}-{DAYS[s[-1]]}"
    return ", ".join(DAYS[d] for d in s)


def _weeks(w: tuple) -> str:
    on = [str(i + 1) for i, v in enumerate(w) if v]
    if len(on) == 5:
        return "every week"
    if not on:
        return "no weeks listed"
    return f"weeks {', '.join(on)} of the month"


def rule_list(ctx: CurbContext, today: date) -> list[dict]:
    out: list[dict] = []

    # street sweeping: one line per day/hours (rows for the same slot are merged: weeks 1,3 + 2,4 -> 1,2,3,4)
    merged: dict[tuple, dict] = {}
    for r in ctx.sweeping:
        key = (r.weekday_num if r.weekday_num is not None else 9, r.weekday_raw, r.from_hour, r.to_hour)
        m = merged.setdefault(key, {"weeks": [0, 0, 0, 0, 0], "holidays": 0, "side": r.block_side or r.cnn_side})
        m["weeks"] = [a or b for a, b in zip(m["weeks"], r.weeks)]
        m["holidays"] = m["holidays"] or r.holidays
    for (num, raw, fh, th), m in sorted(merged.items(), key=lambda kv: (kv[0][0], kv[0][2])):
        day = DAYS[num] if num != 9 else (raw or "?")
        text = f"{day} {_hour(fh)}-{_hour(th)}, {_weeks(tuple(m['weeks']))}."
        text += " Also on holidays." if m["holidays"] else " Not on holidays."
        out.append({"kind": "sweeping", "title": "Street sweeping", "text": text,
                    "detail": f"{m['side']} side" if m["side"] else None})

    # posted regulations near the point (time limits, RPP, tow-away, no parking ...)
    for g in ctx.regulations:
        parts = []
        if g.days:
            parts.append(g.days)
        if g.begin_min is not None and g.end_min is not None:
            parts.append(f"{_clock(g.begin_min)}-{_clock(g.end_min)}")
        elif g.hours_raw:
            parts.append(g.hours_raw)
        if g.hr_limit:
            parts.append(f"{g.hr_limit:g} hour limit")
        if g.rpp_areas:
            parts.append(f"permit area {', '.join(g.rpp_areas)} exempt")
        if g.exceptions:
            parts.append(g.exceptions)
        out.append({"kind": "regulation", "title": g.regulation.title() if g.regulation.isupper() else g.regulation,
                    "text": ", ".join(parts) or (g.reg_details or "See posted signs."),
                    "detail": f"{g.distance_m:.0f} m away"})

    # meter: cap color + today's valid schedule rows grouped by identical hours
    m = ctx.meter
    if m:
        cap = (m.cap_color or "").lower()
        out.append({"kind": "meter", "title": f"Meter {m.post_id}",
                    "text": f"{(m.cap_color or 'Unknown').title()} cap: {CAPS.get(cap, 'meter')}.",
                    "detail": f"{m.distance_m:.0f} m away" + (" (Port of SF)" if (m.jurisdiction or "").upper().startswith("PORT") else "")})
        groups: dict[tuple, set[int]] = defaultdict(set)
        for p in m.policies:
            if p.start_date and p.start_date > today or p.end_date and p.end_date < today:
                continue
            groups[(p.start_min, p.end_min, p.schedule_type, p.hourly_rate, p.time_limit_minutes)].add(p.day_num)
        for (s, e, typ, rate, limit), days in sorted(groups.items(), key=lambda kv: (min(kv[1]), kv[0][0])):
            bits = [TYPES.get(typ, typ)]
            if rate:
                bits.append(f"${rate:.2f}/hr")
            if limit:
                bits.append(f"{limit // 60} hr limit" if limit % 60 == 0 else f"{limit} min limit")
            out.append({"kind": "meter_hours", "title": f"Meter: {_days(days)} {_clock(s)}-{_clock(e)}",
                        "text": ", ".join(bits), "detail": None})
    elif ctx.nearby_meter_caps:
        out.append({"kind": "meter", "title": "Meters nearby", "text": f"Cap colors: {', '.join(ctx.nearby_meter_caps)}",
                    "detail": None})

    if not out:
        out.append({"kind": "none", "title": "No city rules found",
                    "text": "The city data has no sweeping, meter or posted rule for this curb. Check the signs.",
                    "detail": None})
    return out
