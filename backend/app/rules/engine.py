"""Parking rules engine: CurbContext + time (+ optional photo analysis) -> Facts.

Every rule becomes concrete time windows for the next 7 days:
    no_parking  street sweeping, tow-away, no-parking regulations, red/blue curb, commercial meters
    paid        meter OP/ALT buckets with a rate, pay-or-permit zones
    limit       time limits (meter buckets, "Time limited" regulations)
    unsure      things we cannot decide (meter out of service, loading zones)
    prepay      meter PRE buckets: free now, payment starts at the next OP bucket
The verdict for "now" and the leave-by time are read off those windows. Pure Python, no DB,
so every scenario is unit-tested.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from app.rules.calendar import (DAY_ABBR, FULL, PARTIAL, at_minutes, clock, duration_text, holiday, money,
                                parse_days, span_text, to_sf, week_of_month, when_text)
from app.rules.context import CurbContext

HORIZON_DAYS = 7
Verdict = Literal["legal", "legal_with_limits", "illegal", "unsure"]
MIN_CURB_CONFIDENCE = 0.7


# ------------------------------------------------------------------ inputs
@dataclass
class VisionHints:
    """What the VLM saw, after guardrails (see SpotAnalysis.normalized())."""
    curb_color: str | None = None
    curb_painted: bool = False
    curb_confidence: float = 0.0
    parking_signs: list[tuple[str, str]] = field(default_factory=list)   # (kind, text)
    fire_hydrant: bool = False
    driveway: bool = False


@dataclass
class DriverOptions:
    rpp_area: str | None = None          # residential permit area letter the driver holds, e.g. "N"
    disabled_placard: bool = False


@dataclass
class Window:
    start: datetime
    end: datetime
    kind: str
    source: str
    label: str
    rate: float | None = None
    limit_min: int | None = None
    group: str = ""
    safety: bool = False


# ------------------------------------------------------------------ output
class Facts(BaseModel):
    verdict: Verdict
    confidence: Literal["high", "medium", "low"]
    street: str | None
    checked_at: str
    checked_at_text: str
    holiday_text: str | None = None
    leave_by: str | None = None
    leave_by_text: str | None = None
    leave_by_reason: str | None = None
    can_park_from_text: str | None = None
    pay_required_now: bool = False
    hourly_rate_text: str | None = None
    pay_until_text: str | None = None
    pay_from_text: str | None = None
    estimated_cost_text: str | None = None
    time_limit_text: str | None = None
    next_street_sweeping_text: str | None = None
    reasons: list[str] = []
    warnings: list[str] = []
    sources: dict = {}

    def for_llm(self) -> dict:
        """Only human-readable fields: the LLM never sees ISO timestamps or raw ids."""
        return self.model_dump(exclude={"checked_at", "leave_by", "sources"}, exclude_none=True)


# ------------------------------------------------------------------ helpers
def _days(now: datetime) -> list[date]:
    start = now.date() - timedelta(days=1)          # yesterday: windows that cross midnight
    return [start + timedelta(days=i) for i in range(HORIZON_DAYS + 2)]


def _merge(windows: list[Window]) -> list[tuple[datetime, datetime, Window]]:
    """Merge overlapping/adjacent windows; keep the first window as representative."""
    out: list[list] = []
    for w in sorted(windows, key=lambda w: w.start):
        if out and w.start <= out[-1][1]:
            out[-1][1] = max(out[-1][1], w.end)
        else:
            out.append([w.start, w.end, w])
    return [tuple(x) for x in out]


def _contains(w: Window, t: datetime) -> bool:
    return w.start <= t < w.end


_DAY_WORDS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def _sign_days(text: str) -> set[int]:
    t = text.lower()
    return {n for w, n in _DAY_WORDS.items() if w in t}


def _sign_hours(text: str) -> tuple[int, int] | None:
    """'6 AM TO 8 AM' -> (6, 8); '12 MIDNIGHT TO 6 AM' -> (0, 6); None if not readable."""
    import re
    t = text.upper().replace(".", "").replace("MIDNIGHT", "12 AM").replace("NOON", "12 PM")
    m = re.search(r"(\d{1,2})(?::\d\d)?\s*(AM|PM)\s*(?:TO|-)\s*(\d{1,2})(?::\d\d)?\s*(AM|PM)", t)
    if not m:
        return None
    def h(n, ap):
        n = int(n) % 12
        return n + 12 if ap == "PM" else n
    return h(m.group(1), m.group(2)), h(m.group(3), m.group(4)) or 24


# ------------------------------------------------------------------ window builders
def _sweeping_windows(ctx: CurbContext, now: datetime) -> list[Window]:
    out = []
    for day in _days(now):
        hol = holiday(day)
        wom = week_of_month(day)
        for r in ctx.sweeping:
            if r.weekday_num is None:      # "Holiday" rows: swept on (partial) holidays
                applies = (r.weekday_raw or "").lower().startswith("holiday") and bool(hol) and hol[1] == PARTIAL
            else:
                applies = r.weekday_num == day.weekday() and r.weeks[wom - 1] == 1
                if applies and hol:
                    night = r.from_hour < 6     # SFMTA: nightly sweeping 12am-6am
                    applies = hol[1] == PARTIAL and (night or r.holidays == 1)
            if not applies or r.from_hour == r.to_hour:
                continue
            s = at_minutes(day, r.from_hour * 60)
            e = at_minutes(day if r.to_hour > r.from_hour else day + timedelta(days=1), r.to_hour * 60)
            out.append(Window(s, e, "no_parking", "street_sweeping", f"Street sweeping {span_text(s, e)}"))
    return out


def _meter_windows(ctx: CurbContext, now: datetime, warnings: list[str]) -> list[Window]:
    m = ctx.meter
    if not m:
        return []
    end_h = now + timedelta(days=HORIZON_DAYS)
    if (m.active_meter_flag or "").upper() == "T":
        return [Window(now, end_h, "unsure", "meter", "The meter here is temporarily out of service: follow the posted signs")]
    cap = (m.cap_color or "").lower()
    if cap in ("black", "brown", "purple"):
        who = {"black": "motorcycles", "brown": "tour buses", "purple": "boat trailers"}[cap]
        return [Window(now, end_h, "no_parking", "meter", f"{m.cap_color}-cap meter: {who} only")]
    port = (m.jurisdiction or "").upper() == "PORT"     # Port of SF meters are enforced every day
    if m.meter_type == "MS" or m.pay_station_id:
        warnings.append("Pay at the nearby pay station (multi-space meter)")
    out = []
    for day in _days(now):
        hol = None if port else holiday(day)
        for p in m.policies:
            if p.day_num != day.weekday():
                continue
            if (p.start_date and p.start_date > day) or (p.end_date and p.end_date < day):
                continue
            st = (p.schedule_type or "").upper()
            if hol and (hol[1] == FULL or st == "TOW"):    # meters off on full holidays; commuter tow off on all
                continue
            s, e = at_minutes(day, p.start_min), at_minutes(day, p.end_min)
            if e <= s:
                continue
            span = span_text(s, e)
            if st == "TOW":
                out.append(Window(s, e, "no_parking", "meter", f"Tow-away zone {span}"))
            elif st in ("OP", "ALT"):
                if cap in ("yellow", "red"):
                    out.append(Window(s, e, "no_parking", "meter",
                                      f"{m.cap_color}-cap meter: commercial vehicles only {span}"))
                elif p.hourly_rate is not None:
                    out.append(Window(s, e, "paid", "meter", f"Metered {span}", rate=p.hourly_rate))
                    if p.time_limit_minutes:
                        out.append(Window(s, e, "limit", "meter", "while the meter is running",
                                          limit_min=int(p.time_limit_minutes), group="meter"))
                else:
                    out.append(Window(s, e, "unsure", "meter", f"Special meter schedule {span}: check the meter"))
            elif st == "PRE":
                out.append(Window(s, e, "prepay", "meter", f"Free now, prepay accepted {span}"))
    return out


def _regulation_windows(ctx: CurbContext, now: datetime, opts: DriverOptions, warnings: list[str]) -> list[Window]:
    out = []
    for r in ctx.regulations:
        reg = r.regulation.strip().lower()
        if reg == "no oversized vehicles":
            warnings.append("No oversized vehicles on this block (large vans, RVs, trucks)")
            continue
        if reg == "time limited" and opts.rpp_area and opts.rpp_area.upper() in {a.upper() for a in r.rpp_areas}:
            warnings.append(f"Your area {opts.rpp_area.upper()} permit exempts you from the time limit here")
            continue
        days = parse_days(r.days) or set(range(7))
        all_day = r.begin_min is None or r.end_min is None or r.begin_min == r.end_min
        for day in _days(now):
            if day.weekday() not in days:
                continue
            hol = holiday(day)
            if all_day:
                s, e = at_minutes(day, 0), at_minutes(day, 1440)
            else:
                s = at_minutes(day, r.begin_min)
                e = at_minutes(day if r.end_min > r.begin_min else day + timedelta(days=1), r.end_min)
            span = span_text(s, e) if not all_day else "all day"
            if reg in ("no parking any time", "no parking anytime", "no stopping"):
                out.append(Window(s, e, "no_parking", "regulation", r.regulation.capitalize(), safety=True))
            elif reg in ("limited no parking", "no overnight parking"):
                out.append(Window(s, e, "no_parking", "regulation", f"{r.regulation} {span}", safety=True))
            elif reg == "government permit":
                who = f" ({r.agency})" if r.agency else ""
                out.append(Window(s, e, "no_parking", "regulation", f"Government permit only{who} {span}"))
            elif reg == "time limited":
                if hol or not r.hr_limit:          # general time limits are off on every holiday
                    continue
                out.append(Window(s, e, "limit", "regulation", f"on this block ({span})",
                                  limit_min=int(r.hr_limit * 60), group=f"reg{r.id}"))
            elif reg in ("pay or permit", "paid + permit"):
                if ctx.meter or (hol and hol[1] == FULL):
                    continue
                out.append(Window(s, e, "paid", "regulation", f"Pay or permit zone {span}"))
            else:
                warnings.append(f"City data also lists '{r.regulation}' here")
                break
    return out


def _curb_windows(v: VisionHints | None, now: datetime, opts: DriverOptions, warnings: list[str]) -> list[Window]:
    if not v:
        return []
    end_h = now + timedelta(days=HORIZON_DAYS)
    out = []
    color = (v.curb_color or "").lower()
    if v.curb_painted and color not in ("", "grey", "unknown"):
        if v.curb_confidence < MIN_CURB_CONFIDENCE:
            warnings.append(f"The curb in your photo may be {color}: please check")
        elif color == "red":
            out.append(Window(now, end_h, "no_parking", "curb", "Red curb: no stopping or parking", safety=True))
        elif color == "blue":
            if not opts.disabled_placard:
                out.append(Window(now, end_h, "no_parking", "curb", "Blue curb: disabled placard only", safety=True))
        elif color == "yellow":
            out.append(Window(now, end_h, "unsure", "curb",
                              "Yellow curb: commercial loading during posted hours, check the curb stencil"))
        elif color == "white":
            out.append(Window(now, end_h, "unsure", "curb",
                              "White curb: passenger loading only during posted hours"))
        elif color == "green":
            if holiday(now.date()):
                warnings.append(f"Green curb: short time limit on normal days, not enforced today ({holiday(now.date())[0]})")
            else:
                warnings.append("Green curb: short time limit, check the time stenciled on the curb")
    if v.fire_hydrant:
        warnings.append("Fire hydrant in your photo: do not park within 15 ft of it")
    if v.driveway:
        warnings.append("Driveway in your photo: do not block it")
    return out


# ------------------------------------------------------------------ main
def evaluate(ctx: CurbContext, at: datetime, vision: VisionHints | None = None,
             opts: DriverOptions | None = None) -> Facts:
    now = to_sf(at)
    opts = opts or DriverOptions()
    warnings: list[str] = []
    reasons: list[str] = []
    horizon = now + timedelta(days=HORIZON_DAYS)

    windows = (_sweeping_windows(ctx, now) + _meter_windows(ctx, now, warnings)
               + _regulation_windows(ctx, now, opts, warnings) + _curb_windows(vision, now, opts, warnings))
    windows = [w for w in windows if w.end > now and w.start < horizon]
    active = [w for w in windows if _contains(w, now)]

    hol = holiday(now.date())
    holiday_text = None
    if hol:
        holiday_text = (f"Today is {hol[0]}: meters, street sweeping and time limits are not enforced"
                        if hol[1] == FULL else
                        f"Today is {hol[0]}: meters and night sweeping are enforced; daytime sweeping, "
                        f"time limits and permit zones are not")

    # photo signs vs city data
    unconfirmed_sign = False
    if vision:
        city_sweep_days = {r.weekday_num for r in ctx.sweeping if r.weekday_num is not None}
        city_sweep_hours = {(r.from_hour, r.to_hour) for r in ctx.sweeping}
        for kind, txt in vision.parking_signs:
            one_line = " ".join(txt.split())
            # The VLM's `kind` label is unreliable (it called a sweeping sign "no_parking"),
            # so judge by the sign's own words: sweeping/cleaning + days that city data also has.
            is_sweep_sign = kind == "street_sweeping" or any(w in one_line.lower() for w in ("sweep", "street clean"))
            if is_sweep_sign and _sign_days(one_line) & city_sweep_days:
                sign_hours = _sign_hours(one_line)
                if sign_hours and city_sweep_hours and sign_hours not in city_sweep_hours:
                    unconfirmed_sign = True
                    warnings.append(f"The sweeping sign in your photo ({one_line}) shows different hours than "
                                    f"city data: please check it")
                    continue
                reasons.append(f"The street sweeping sign in your photo matches city data ({one_line})")
            else:
                unconfirmed_sign = True
                warnings.append(f"Your photo may show a sign the city data doesn't list: \"{one_line}\". Please check it")

    # ---- verdict for right now
    no_park_now = [w for w in active if w.kind == "no_parking"]
    unsure_now = [w for w in active if w.kind == "unsure"]
    paid_now = [w for w in active if w.kind == "paid"]
    green_curb = any(w.startswith("Green curb") for w in warnings)

    # leave-by: next no-parking start, or a time limit running out (each limit counted per window)
    candidates: list[tuple[datetime, str]] = []
    future_np = sorted((w for w in windows if w.kind == "no_parking" and w.start > now), key=lambda w: w.start)
    if future_np:
        candidates.append((future_np[0].start, future_np[0].label))
    limit_now_text = None
    groups: dict[str, list[Window]] = {}
    for w in windows:
        if w.kind == "limit":
            groups.setdefault(w.group, []).append(w)
    for ws in groups.values():
        for s, e, rep in _merge(ws):
            if e <= now:
                continue
            start = max(now, s)
            deadline = start + timedelta(minutes=rep.limit_min)
            if s <= now < e:
                limit_now_text = f"{duration_text(rep.limit_min)} {rep.label} (until {when_text(e, now)})"
            if deadline < e:
                candidates.append((deadline, f"time limit of {duration_text(rep.limit_min)} {rep.label}"))
                break
    leave_by, leave_reason = min(candidates, key=lambda c: c[0]) if candidates else (None, None)

    # ---- payment
    rate = pay_until = None
    if paid_now:
        rates = [w.rate for w in paid_now if w.rate is not None]
        rate = max(rates) if rates else None
        for s, e, _ in _merge([w for w in windows if w.kind == "paid"]):
            if s <= now < e:
                pay_until = e
    next_paid = next((w for w in sorted(windows, key=lambda w: w.start)
                      if w.kind == "paid" and w.start > now and w.start - now < timedelta(hours=24)), None)

    # ---- verdict
    if not ctx.matched and not ctx.meter and not ctx.regulations and not no_park_now:
        verdict: Verdict = "unsure"
        reasons.insert(0, "This location could not be matched to a San Francisco street in the city data")
    elif no_park_now:
        verdict = "illegal"
    elif unsure_now:
        verdict = "unsure"
    elif paid_now or limit_now_text or green_curb or (leave_by and leave_by - now < timedelta(hours=24)):
        verdict = "legal_with_limits"
    else:
        verdict = "legal"

    can_park_from = None
    if verdict == "illegal":
        leave_by = leave_reason = None          # they must move now; a later deadline would only confuse
        for w in no_park_now:
            reasons.append(f"{w.label}: no parking right now")
        merged = _merge([w for w in windows if w.kind == "no_parking"])
        for s, e, _ in merged:
            if s <= now < e:
                can_park_from = None if e >= horizon else when_text(e, now)
    for w in unsure_now:
        reasons.append(w.label)
    if paid_now:
        reasons.append(f"Metered: pay {money(rate) + '/hr' if rate else 'at the meter'}"
                       + (f" until {when_text(pay_until, now)}" if pay_until else ""))
    elif next_paid and verdict != "illegal":
        reasons.append(f"Free now; payment starts {when_text(next_paid.start, now)}")
    if limit_now_text and verdict != "illegal":
        reasons.append(f"Time limit: {limit_now_text}")
    if leave_by and verdict != "illegal":
        reasons.append(f"Move by {when_text(leave_by, now)}: {leave_reason}")

    next_sweep = next((w for w in sorted(windows, key=lambda w: w.start)
                       if w.source == "street_sweeping" and w.end > now), None)
    if next_sweep and verdict != "illegal" and (not leave_by or next_sweep.start != leave_by):
        reasons.append(f"Next street sweeping: {next_sweep.label.replace('Street sweeping ', '')}")
    if holiday_text:
        reasons.append(holiday_text)

    est = None
    if rate and pay_until:
        stop = min(pay_until, leave_by) if leave_by else pay_until
        hours = max(0.0, (stop - now).total_seconds() / 3600)
        est = f"{money(rate * hours)} if you stay until {when_text(stop, now)}"

    confidence = "high"
    if not ctx.matched:
        confidence = "low"
    elif (not ctx.side_confident or ctx.other_street_close or unconfirmed_sign
          or (ctx.meter and (ctx.meter.cap_color or "").lower() in ("yellow", "red"))):
        confidence = "medium"
    if not ctx.side_confident and ctx.matched:
        warnings.append("Couldn't tell which side of the street you are on: rules for both sides are included")
    if ctx.other_street_close:
        warnings.append("You are near an intersection: make sure this is the street you parked on")

    return Facts(
        verdict=verdict, confidence=confidence, street=ctx.street,
        checked_at=now.isoformat(), checked_at_text=f"{DAY_ABBR[now.weekday()]} {clock(now)}",
        holiday_text=holiday_text,
        leave_by=leave_by.isoformat() if leave_by else None,
        leave_by_text=when_text(leave_by, now) if leave_by else None,
        leave_by_reason=leave_reason,
        can_park_from_text=can_park_from,
        pay_required_now=bool(paid_now),
        hourly_rate_text=f"{money(rate)}/hr" if rate else None,
        pay_until_text=when_text(pay_until, now) if pay_until else None,
        pay_from_text=when_text(next_paid.start, now) if (next_paid and not paid_now) else None,
        estimated_cost_text=est,
        time_limit_text=limit_now_text,
        next_street_sweeping_text=next_sweep.label.replace("Street sweeping ", "") if next_sweep else None,
        reasons=list(dict.fromkeys(reasons)),
        warnings=list(dict.fromkeys(warnings)),
        sources={
            "street_sweeping_rows": len(ctx.sweeping),
            "regulations": [r.regulation for r in ctx.regulations],
            "meter_post_id": ctx.meter.post_id if ctx.meter else None,
            "meter_cap_color": ctx.meter.cap_color if ctx.meter else None,
            "distance_to_street_m": ctx.distance_to_street_m,
            "side": ctx.side,
        },
    )
