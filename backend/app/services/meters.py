"""Parking meters for a photo: when the AI (or the user) sees a meter, which city meters are in that lane?

Data: DataSF meters (8vzz-qzz9) + meter schedules (qq7v-hds4), copied daily into city_parking_meters /
city_meter_policies. No meter ID is read from the photo: the backend uses the photo's GPS position only.
  1. rules.context.lookup() finds the street segment and the driver's side of it, and keeps the active
     meters on that side within LANE_RADIUS_M (about half a block each way) -> "meters in that lane"
  2. meters on a cross street (different street name) are dropped when the street is known
  3. nearest first; the nearest regular (grey/green) meter is the suggested one
For each meter: cap color meaning, today's schedule, rate and time limit right now, and when paid hours start.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Engine

from app.rules.calendar import clock, money
from app.rules.summary import CAPS, TYPES, _clock, _days

LANE_RADIUS_M = 60          # about half a block each way along the same curb


def _point(lat: float, lng: float) -> str:
    return '{"type":"Point","coordinates":[%r,%r]}' % (lng, lat)


def _details(c, m: dict, now: datetime) -> dict:
    """Today's schedule and the rule in force now for one meter."""
    today, minute, dow = now.date(), now.hour * 60 + now.minute, now.weekday()
    rows = c.execute(text("""
        SELECT day_num, start_min, end_min, schedule_type, hourly_rate, time_limit_minutes
        FROM city_meter_policies
        WHERE post_id = :pid AND (start_date IS NULL OR start_date <= :d) AND (end_date IS NULL OR end_date >= :d)
        ORDER BY day_num, start_min"""), {"pid": m["post_id"], "d": today}).mappings().all()
    week: dict[tuple, set[int]] = defaultdict(set)
    now_row = next_paid = None
    for r in rows:
        week[(r["start_min"], r["end_min"], r["schedule_type"], r["hourly_rate"], r["time_limit_minutes"])].add(r["day_num"])
        if r["day_num"] == dow:
            if r["start_min"] <= minute < r["end_min"]:
                now_row = r
            elif r["start_min"] > minute and r["schedule_type"] == "OP" and next_paid is None:
                next_paid = r
    schedule = []
    for (s, e, typ, rate, limit), days in sorted(week.items(), key=lambda kv: (min(kv[1]), kv[0][0])):
        if typ == "FREE":
            continue
        bits = [TYPES.get(typ, typ)] + ([f"${float(rate):.2f}/hr"] if rate else []) + \
               ([f"{limit // 60} hr limit" if limit % 60 == 0 else f"{limit} min limit"] if limit else [])
        schedule.append(f"{_days(days)} {_clock(s)}-{_clock(e)}: {', '.join(bits)}")
    paid_now = bool(now_row and now_row["schedule_type"] == "OP")
    tow_now = bool(now_row and now_row["schedule_type"] == "TOW")
    rate = float(now_row["hourly_rate"]) if paid_now and now_row["hourly_rate"] is not None else None
    limit = now_row["time_limit_minutes"] if now_row else None
    if tow_now:
        now_text = "Tow-away hours now: no parking"
    elif paid_now:
        now_text = f"Paid now{f': {money(rate)}/hr' if rate else ''}" + \
                   (f", {limit} min limit" if limit and limit % 60 else f", {limit // 60} hr limit" if limit else "") + \
                   f" until {_clock(now_row['end_min'])}"
    elif next_paid:
        now_text = f"Free now. Paid from {_clock(next_paid['start_min'])} today" + \
                   (f" ({money(float(next_paid['hourly_rate']))}/hr)" if next_paid["hourly_rate"] else "")
    else:
        now_text = "Free now (no paid hours left today)"
    cap = (m["cap_color"] or "").lower()
    return {
        "post_id": m["post_id"], "street": " ".join(x for x in (m["street_num"], m["street_name"]) if x) or None,
        "cap_color": m["cap_color"], "cap_meaning": CAPS.get(cap, "meter"),
        "car_meter": cap in ("grey", "gray", "green"),
        "distance_m": round(float(m["d"]), 1), "lat": float(m["lat"]), "lng": float(m["lng"]),
        "pay_station_id": m["pay_station_id"], "jurisdiction": m["jurisdiction"],
        "paid_now": paid_now, "rate_now": rate, "rate_now_text": f"{money(rate)}/hr" if rate else None,
        "time_limit_minutes": limit, "now_text": now_text, "schedule": schedule, "checked_at": now.isoformat(),
        "checked_at_text": clock(now),
    }


def candidates(engine: Engine, lat: float, lng: float, now: datetime, limit: int = 5) -> list[dict]:
    """City meters on the same side of the same block as (lat, lng), nearest first."""
    from app.rules.context import lookup
    ctx = lookup(engine, lat, lng, on_date=now.date(), meter_radius_m=LANE_RADIUS_M)
    ids = ctx.lane_meter_ids
    if not ids:
        return []
    with engine.connect() as c:
        rows = [dict(r) for r in c.execute(text("""
            SELECT post_id, street_name, street_num, cap_color, pay_station_id, jurisdiction,
                   ST_Latitude(location) AS lat, ST_Longitude(location) AS lng,
                   ST_Distance_Sphere(location, ST_GeomFromGeoJSON(:p)) AS d
            FROM city_parking_meters WHERE post_id IN :ids ORDER BY d""").bindparams(bindparam("ids", expanding=True)),
            {"p": _point(lat, lng), "ids": ids}).mappings().all()]
        street = (ctx.street or "").upper()
        same_street = [r for r in rows if r["street_name"] and r["street_name"].upper().split()[0] in street]
        rows = (same_street or rows)[:limit]
        out = [_details(c, r, now) for r in rows]
    suggested = next((m for m in out if m["car_meter"]), out[0] if out else None)
    for m in out:
        m["suggested"] = m is suggested
        m["side"] = ctx.side if ctx.side_confident else None
    return out


def get(engine: Engine, post_id: str, lat: float, lng: float, now: datetime) -> dict | None:
    """One meter picked by the user: it must be one of the lane's meters."""
    return next((m for m in candidates(engine, lat, lng, now, limit=50) if m["post_id"] == post_id), None)
