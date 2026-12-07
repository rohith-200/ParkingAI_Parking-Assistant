"""Shared logic for parking_slots: opening hours, prices, availability, photos, output shape.

Availability is time-based: free slots for [start, end) = total_slots minus bookings
(booked / arrived) that overlap that window. So future bookings work for any date.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection

from app.rules.calendar import DAY_ABBR, clock, now_sf, to_sf
from app.services.park_check import photo_url, save_photo

MAX_PHOTOS = 6
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MIN_BOOKING = timedelta(minutes=30)
MAX_BOOKING = timedelta(days=7)
CENT = Decimal("0.01")

SLOT_COLS = ("id, type, owner_id, reporter_id, application_id, name, business_name, business_type, "
             "business_type_other, phone, email, address, description, rules_text, lat, lng, total_slots, "
             "price_per_hour, price_per_day, is_24h, open_min, close_min, open_days, is_open, is_active, cars_fit, "
             "curb_color, spot_colors, meter_seen, meter_post_id, meter, no_parking_zone, driveway, details_source, verdict, status, confirmations, "
             "last_seen_free_at, created_at, updated_at")


def now_naive(at: datetime | None = None) -> datetime:
    """SF local time without tzinfo, the way times are stored in MySQL."""
    return (to_sf(at) if at else now_sf()).replace(tzinfo=None).replace(microsecond=0)


def naive(dt: datetime) -> datetime:
    return to_sf(dt).replace(tzinfo=None)


# ------------------------------------------------------------------ hours and days
def parse_days(v: str | None) -> set[int]:
    if not v:
        return set(range(7))
    return {int(x) for x in v.split(",") if x.strip().isdigit() and 0 <= int(x) <= 6}


def days_to_str(days: list[int] | set[int] | None) -> str:
    d = sorted(set(days)) if days else list(range(7))
    if any(x < 0 or x > 6 for x in d):
        raise HTTPException(422, "open_days must be numbers 0 (Mon) to 6 (Sun)")
    return ",".join(str(x) for x in d)


def days_text(v: str | None) -> str:
    d = sorted(parse_days(v))
    if d == list(range(7)):
        return "Every day"
    if d == list(range(5)):
        return "Mon-Fri"
    if d == list(range(6)):
        return "Mon-Sat"
    return ", ".join(DAY_ABBR[x] for x in d)


def hhmm_to_min(v: str | None) -> int | None:
    if v is None or v == "":
        return None
    try:
        h, m = str(v).strip().split(":")
        total = int(h) * 60 + int(m)
    except ValueError:
        raise HTTPException(422, f"Time must be HH:MM (24-hour), got {v!r}")
    if not 0 <= total <= 1440 or not 0 <= int(m) < 60:
        raise HTTPException(422, f"Time out of range: {v!r}")
    return total


def min_to_hhmm(m: int | None) -> str | None:
    return None if m is None else f"{m // 60:02d}:{m % 60:02d}"


def hours_fields(is_24h: bool, open_time: str | None, close_time: str | None) -> dict:
    if is_24h:
        return {"is_24h": 1, "open_min": None, "close_min": None}
    o, c = hhmm_to_min(open_time), hhmm_to_min(close_time)
    if o is None or c is None:
        raise HTTPException(422, "Give opening and closing time (HH:MM), or choose open 24 hours")
    if o % 1440 == c % 1440:
        raise HTTPException(422, "Opening and closing time are the same: choose open 24 hours instead")
    return {"is_24h": 0, "open_min": o, "close_min": c}


def open_interval(s: dict, t: datetime) -> tuple[datetime, datetime] | None:
    """Open period containing time t, or None if closed at t. Handles open days and overnight hours."""
    days = parse_days(s.get("open_days"))
    day = datetime(t.year, t.month, t.day)
    if s["is_24h"]:
        return (day, day + timedelta(days=1)) if t.weekday() in days else None
    o, c = s["open_min"], s["close_min"]
    if o is None or c is None:
        return None
    tm = t.hour * 60 + t.minute
    if o < c:
        if o <= tm < c and t.weekday() in days:
            return day + timedelta(minutes=o), day + timedelta(minutes=c)
        return None
    if tm >= o and t.weekday() in days:                       # overnight, evening part
        return day + timedelta(minutes=o), day + timedelta(days=1, minutes=c)
    prev = day - timedelta(days=1)
    if tm < c and prev.weekday() in days:                     # overnight, morning part (opened yesterday)
        return prev + timedelta(minutes=o), day + timedelta(minutes=c)
    return None


def check_open(s: dict, start: datetime, end: datetime) -> str | None:
    """None if the place is open for the whole [start, end), else a reason the user can read."""
    if s["is_24h"]:
        days = parse_days(s.get("open_days"))
        d = start
        while d < end:
            if d.weekday() not in days:
                return f"Closed on {DAY_ABBR[d.weekday()]} ({days_text(s.get('open_days'))})"
            d = datetime(d.year, d.month, d.day) + timedelta(days=1)
        return None
    period = open_interval(s, start)
    if period is None:
        return f"Closed at that time ({hours_text(s)})"
    if end > period[1]:
        return f"It closes at {clock(period[1])}: choose an earlier end time"
    return None


def hours_text(s: dict) -> str:
    days = days_text(s.get("open_days"))
    if s["is_24h"]:
        return f"Open 24 hours, {days}"
    if s["open_min"] is None:
        return "Hours not set"
    t = lambda m: clock(datetime(2000, 1, 1) + timedelta(minutes=m % 1440))  # noqa: E731
    return f"{t(s['open_min'])}-{t(s['close_min'])}, {days}"


# ------------------------------------------------------------------ prices
def price_quote(s: dict, start: datetime, end: datetime) -> dict:
    """Full days x daily price + remaining hours x hourly price (remaining part never costs more than a day)."""
    hourly = Decimal(s["price_per_hour"]) if s["price_per_hour"] is not None else None
    daily = Decimal(s["price_per_day"]) if s["price_per_day"] is not None else None
    minutes = int((end - start).total_seconds() // 60)
    hours = Decimal(minutes) / Decimal(60)
    if hourly is None and daily is None:
        raise HTTPException(409, "This place has no prices set")
    if daily is not None:
        days = minutes // (24 * 60)
        rest_h = Decimal(minutes - days * 24 * 60) / Decimal(60)
        rest = min(rest_h * hourly, daily) if hourly is not None else (daily if rest_h > 0 else Decimal(0))
        total = days * daily + rest
        parts = []
        if days:
            parts.append(f"{days} day{'s' if days != 1 else ''} x ${daily:.2f}")
        if rest_h:
            parts.append(f"{rest_h.normalize():f} h x ${hourly:.2f}" if hourly is not None and rest < daily
                         else "1 day rate for the remaining hours")
    else:
        days, rest_h = 0, hours
        total = hours * hourly
        parts = [f"{hours.normalize():f} h x ${hourly:.2f}"]
    total = total.quantize(CENT, rounding=ROUND_HALF_UP)
    return {"total": float(total), "total_text": f"${total:.2f}", "hours": float(hours),
            "breakdown": " + ".join(parts),
            "price_per_hour": float(hourly) if hourly is not None else None,
            "price_per_day": float(daily) if daily is not None else None}


# ------------------------------------------------------------------ availability
def validate_window(start: datetime, end: datetime, now: datetime, allow_started: bool = False) -> None:
    if end <= start:
        raise HTTPException(422, "End time must be after start time")
    if end - start < MIN_BOOKING:
        raise HTTPException(422, "Minimum booking is 30 minutes")
    if end - start > MAX_BOOKING:
        raise HTTPException(422, "Maximum booking is 7 days")
    if not allow_started and start < now - timedelta(minutes=5):
        raise HTTPException(422, "Start time is in the past")
    if start > now + timedelta(days=60):
        raise HTTPException(422, "You can book up to 60 days ahead")


def booked_count(c: Connection, slot_id: int, start: datetime, end: datetime, exclude_booking: int | None = None) -> int:
    return int(c.execute(text("""
        SELECT COUNT(*) FROM bookings
        WHERE slot_id = :s AND status IN ('booked', 'arrived') AND start_time < :e AND end_time > :st
          AND id <> :x"""), {"s": slot_id, "st": start, "e": end, "x": exclude_booking or 0}).scalar())


def free_slots(c: Connection, s: dict, start: datetime, end: datetime, exclude_booking: int | None = None) -> int:
    return max(0, int(s["total_slots"]) - booked_count(c, s["id"], start, end, exclude_booking))


# ------------------------------------------------------------------ photos
def store_photos(c: Connection, files: list[bytes], *, slot_id: int | None = None,
                 application_id: int | None = None, start_order: int = 0) -> None:
    for i, data in enumerate(files):
        path = save_photo(data, "places")
        c.execute(text("""INSERT INTO parking_slot_photos (slot_id, application_id, path, sort_order, created_at)
                          VALUES (:s, :a, :p, :o, :now)"""),
                  {"s": slot_id, "a": application_id, "p": path, "o": start_order + i, "now": now_naive()})


def photos_for(c: Connection, *, slot_ids: list[int] | None = None, application_id: int | None = None) -> dict[int, list[dict]]:
    if application_id is not None:
        rows = c.execute(text("SELECT id, application_id AS k, path FROM parking_slot_photos "
                              "WHERE application_id = :a ORDER BY sort_order, id"), {"a": application_id}).mappings().all()
    elif slot_ids:
        rows = c.execute(text("SELECT id, slot_id AS k, path FROM parking_slot_photos WHERE slot_id IN :ids "
                              "ORDER BY sort_order, id").bindparams(bindparam("ids", expanding=True)),
                         {"ids": list(slot_ids)}).mappings().all()
    else:
        return {}
    out: dict[int, list[dict]] = {}
    for r in rows:
        out.setdefault(r["k"], []).append({"id": r["id"], "url": photo_url(r["path"])})
    return out


async def read_photos(uploads) -> list[bytes]:
    files = []
    for u in uploads or []:
        data = await u.read()
        if not data:
            continue
        if len(data) > MAX_PHOTO_BYTES:
            raise HTTPException(413, f"{u.filename}: larger than 10 MB")
        files.append(data)
    if len(files) > MAX_PHOTOS:
        raise HTTPException(422, f"At most {MAX_PHOTOS} photos")
    return files


# ------------------------------------------------------------------ output
def get_slot(c: Connection, slot_id: int, lock: bool = False) -> dict:
    r = c.execute(text(f"SELECT {SLOT_COLS} FROM parking_slots WHERE id = :id AND is_active = 1"
                       + (" FOR UPDATE" if lock else "")), {"id": slot_id}).mappings().first()
    if not r:
        raise HTTPException(404, "Parking place not found")
    return dict(r)


def place_dict(s: dict, photos: list[dict], now: datetime, distance_m: float | None = None) -> dict:
    """Garage / private parking as the app shows it."""
    out = {k: s[k] for k in ("id", "type", "name", "business_name", "business_type", "business_type_other", "phone",
                             "email", "address", "description", "rules_text", "lat", "lng", "total_slots")}
    out.update({
        "price_per_hour": float(s["price_per_hour"]) if s["price_per_hour"] is not None else None,
        "price_per_day": float(s["price_per_day"]) if s["price_per_day"] is not None else None,
        "price_text": " / ".join(x for x in (
            f"${Decimal(s['price_per_hour']):.2f}/hr" if s["price_per_hour"] is not None else "",
            f"${Decimal(s['price_per_day']):.2f}/day" if s["price_per_day"] is not None else "") if x),
        "is_24h": bool(s["is_24h"]), "open_time": min_to_hhmm(s["open_min"]), "close_time": min_to_hhmm(s["close_min"]),
        "open_days": sorted(parse_days(s["open_days"])), "hours_text": hours_text(s),
        "is_open": bool(s["is_open"]), "open_now": bool(s["is_open"]) and open_interval(s, now) is not None,
        "photos": photos, "photo_url": photos[0]["url"] if photos else None,
    })
    if distance_m is not None:
        out["distance_m"] = round(distance_m)
    return out


def street_dict(s: dict, photo: str | None, now: datetime, distance_m: float | None = None) -> dict:
    seen = s["last_seen_free_at"] or s["created_at"]
    out = {k: s[k] for k in ("id", "type", "name", "lat", "lng", "cars_fit", "curb_color", "no_parking_zone",
                             "details_source", "verdict", "status", "confirmations")}
    out.update({
        "meter_seen": None if s["meter_seen"] is None else bool(s["meter_seen"]),
        "driveway": None if s["driveway"] is None else bool(s["driveway"]),
        "uploaded_at": s["created_at"].isoformat(), "last_seen_free_at": seen.isoformat(),
        "minutes_ago": max(0, int((now - seen).total_seconds() // 60)),
        "photo_url": photo,
    })
    colors = s.get("spot_colors")
    if isinstance(colors, str):
        colors = json.loads(colors)
    m = s.get("meter")
    out["meter_post_id"] = s.get("meter_post_id")
    out["meter"] = json.loads(m) if isinstance(m, str) else m
    out["spot_colors"] = colors or ([s["curb_color"]] * (s["cars_fit"] or 1) if s["curb_color"] else [])
    out.update(spaces_summary(out["spot_colors"]))
    out["seen_text"] = ("Seen free just now" if out["minutes_ago"] < 1 else f"Seen free {out['minutes_ago']} min ago")
    if distance_m is not None:
        out["distance_m"] = round(distance_m)
    return out


# Street spots that can be shared: unpainted (grey), green (short-term) and blue (disabled placard only).
SHAREABLE_COLORS = ("grey", "green", "blue")
NOT_SHAREABLE = {
    "red": "Red curb: no stopping or parking at any time",
    "yellow": "Yellow curb: commercial loading only",
    "white": "White curb: passenger loading only",
    "unknown": "Pick the curb color of every space (unpainted, green or blue)",
}


def spaces_summary(colors: list[str]) -> dict:
    """'2 regular, 1 disabled placard only' + counts, for the app's cards."""
    blue = sum(1 for c in colors if c == "blue")
    green = sum(1 for c in colors if c == "green")
    grey = len(colors) - blue - green
    parts = []
    if grey:
        parts.append(f"{grey} regular")
    if green:
        parts.append(f"{green} green (short-term)")
    if blue:
        parts.append(f"{blue} disabled placard only")
    return {"accessible_spaces": blue, "regular_spaces": grey + green, "placard_only": bool(colors) and blue == len(colors),
            "spaces_text": ", ".join(parts)}


def point_json(lat: float, lng: float) -> str:
    return json.dumps({"type": "Point", "coordinates": [lng, lat]})


def unlink_quietly(path: str | None) -> None:
    if path:
        try:
            Path(path).unlink()
        except OSError:
            pass
