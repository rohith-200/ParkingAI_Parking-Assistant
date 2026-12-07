"""Bookings for garages and private parking.

Phase is derived from the clock, never stored:
    upcoming  now < start          -> change start/end, cancel
    current   start <= now < end   -> change END only (extend / shorten); cancel is disabled
    past      end <= now           -> read only
    cancelled status = cancelled
Every create/change locks the parking place row and re-counts overlapping bookings,
so two drivers can never get the last slot for the same time.
"""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from app.rules.calendar import DAY_ABBR, clock
from app.security import CurrentUser
from app.services.slots import (check_open, free_slots, get_slot, naive, now_naive, photos_for, place_dict,
                                price_quote, validate_window)

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PLACE_TYPES = ("garage", "private_parking")

BOOKING_SELECT = """
    SELECT b.id, b.slot_id, b.driver_id, b.start_time, b.end_time, b.total_amount, b.price_detail, b.code, b.status,
           b.vehicle, b.payment_label, b.created_at, b.updated_at,
           s.name AS place_name, s.address AS place_address, s.lat, s.lng, s.owner_id, s.rules_text, s.phone AS place_phone,
           u.name AS driver_name, u.phone AS driver_phone
    FROM bookings b JOIN parking_slots s ON s.id = b.slot_id JOIN users u ON u.id = b.driver_id"""


def phase(b: dict, now: datetime) -> str:
    if b["status"] == "cancelled":
        return "cancelled"
    if now < b["start_time"]:
        return "upcoming"
    if now < b["end_time"]:
        return "current"
    return "past"


def _when_text(start: datetime, end: datetime) -> str:
    s = f"{DAY_ABBR[start.weekday()]} {start.strftime('%b')} {start.day}, {clock(start)}"
    if start.date() == end.date():
        return f"{s}-{clock(end)}"
    return f"{s} - {DAY_ABBR[end.weekday()]} {end.strftime('%b')} {end.day}, {clock(end)}"


def booking_dict(r: dict, now: datetime, photo: str | None = None) -> dict:
    ph = phase(r, now)
    return {
        "id": r["id"], "slot_id": r["slot_id"], "place_name": r["place_name"], "place_address": r["place_address"],
        "place_phone": r["place_phone"], "lat": r["lat"], "lng": r["lng"], "photo_url": photo,
        "driver_id": r["driver_id"], "driver_name": r["driver_name"], "driver_phone": r["driver_phone"],
        "start_time": r["start_time"].isoformat(), "end_time": r["end_time"].isoformat(),
        "when_text": _when_text(r["start_time"], r["end_time"]),
        "total_amount": float(r["total_amount"]), "total_text": f"${r['total_amount']:.2f}",
        "price_detail": json.loads(r["price_detail"]) if isinstance(r["price_detail"], str) else r["price_detail"],
        "code": r["code"], "status": r["status"], "phase": ph, "arrived": r["status"] == "arrived",
        "vehicle": json.loads(r["vehicle"]) if isinstance(r["vehicle"], str) else r["vehicle"],
        "payment_label": r["payment_label"],
        "instructions": r["rules_text"] if ph in ("upcoming", "current") else None,
        "can_cancel": ph == "upcoming",
        "can_change_start": ph == "upcoming",
        "can_change_end": ph in ("upcoming", "current"),
        "cancel_disabled_reason": "A booking in progress can't be cancelled" if ph == "current" else None,
    }


def _load(c: Connection, booking_id: int, lock: bool = False) -> dict:
    r = c.execute(text(BOOKING_SELECT + " WHERE b.id = :id" + (" FOR UPDATE" if lock else "")),
                  {"id": booking_id}).mappings().first()
    if not r:
        raise HTTPException(404, "Booking not found")
    return dict(r)


def _check_place(c: Connection, slot_id: int, start: datetime, end: datetime, exclude: int | None = None) -> tuple[dict, dict]:
    s = get_slot(c, slot_id, lock=True)
    if s["type"] not in PLACE_TYPES:
        raise HTTPException(422, "Street spots can't be booked: just park there")
    if not s["is_open"]:
        raise HTTPException(409, "The owner has closed this place for now")
    reason = check_open(s, start, end)
    if reason:
        raise HTTPException(409, reason)
    if free_slots(c, s, start, end, exclude_booking=exclude) < 1:
        raise HTTPException(409, "No free slot for that time: try another time")
    return s, price_quote(s, start, end)


# ------------------------------------------------------------------ driver
def quote(engine: Engine, slot_id: int, start: datetime, end: datetime, at: datetime | None = None) -> dict:
    now = now_naive(at)
    start, end = naive(start), naive(end)
    validate_window(start, end, now)
    with engine.connect() as c:
        s = get_slot(c, slot_id)
        if s["type"] not in PLACE_TYPES:
            raise HTTPException(422, "Street spots can't be booked")
        reason = None if s["is_open"] else "The owner has closed this place for now"
        reason = reason or check_open(s, start, end)
        free = free_slots(c, s, start, end)
        if not reason and free < 1:
            reason = "No free slot for that time"
        q = price_quote(s, start, end)
    return {"slot_id": slot_id, "start": start.isoformat(), "end": end.isoformat(), "available": reason is None,
            "reason": reason, "free_slots": free, "quote": q, "when_text": _when_text(start, end)}


def create(engine: Engine, user: CurrentUser, slot_id: int, start: datetime, end: datetime,
           at: datetime | None = None) -> dict:
    now = now_naive(at)
    start, end = naive(start), naive(end)
    validate_window(start, end, now)
    with engine.begin() as c:
        s, q = _check_place(c, slot_id, start, end)
        if s["owner_id"] == user.id:
            raise HTTPException(403, "You can't book your own place")
        u = c.execute(text("SELECT vehicle_make, vehicle_model, vehicle_color, license_plate FROM users WHERE id = :id"),
                      {"id": user.id}).mappings().one()
        pay = c.execute(text("SELECT brand, last4 FROM payment_methods WHERE user_id = :u AND is_default = 1 LIMIT 1"),
                        {"u": user.id}).mappings().first()
        label = f"{pay['brand'].title()} ending {pay['last4']}" if pay else "Pay at location"
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
        bid = c.execute(text("""
            INSERT INTO bookings (slot_id, driver_id, start_time, end_time, total_amount, price_detail, code, status,
                                  vehicle, payment_label, created_at, updated_at)
            VALUES (:s, :d, :st, :e, :t, :pd, :code, 'booked', :veh, :pay, :now, :now)"""),
            {"s": slot_id, "d": user.id, "st": start, "e": end, "t": q["total"], "pd": json.dumps(q), "code": code,
             "veh": json.dumps(dict(u)), "pay": label, "now": now}).lastrowid
        b = _load(c, bid)
        photo = (photos_for(c, slot_ids=[slot_id]).get(slot_id) or [{}])[0].get("url")
    return booking_dict(b, now, photo)


def modify(engine: Engine, user: CurrentUser, booking_id: int, start: datetime | None, end: datetime | None,
           at: datetime | None = None) -> dict:
    now = now_naive(at)
    with engine.begin() as c:
        b = _load(c, booking_id, lock=True)
        if b["driver_id"] != user.id:
            raise HTTPException(403, "Not your booking")
        ph = phase(b, now)
        if ph in ("past", "cancelled"):
            raise HTTPException(409, f"A {ph} booking can't be changed")
        new_start = naive(start) if start else b["start_time"]
        new_end = naive(end) if end else b["end_time"]
        if ph == "current":
            if start and new_start != b["start_time"]:
                raise HTTPException(409, "A booking in progress can only change its end time")
            if new_end <= now + timedelta(minutes=5):
                raise HTTPException(422, "The new end time must be at least 5 minutes from now")
            validate_window(new_start, new_end, now, allow_started=True)
        else:
            validate_window(new_start, new_end, now)
        s, q = _check_place(c, b["slot_id"], new_start, new_end, exclude=booking_id)
        c.execute(text("""UPDATE bookings SET start_time = :st, end_time = :e, total_amount = :t, price_detail = :pd,
                          updated_at = :now WHERE id = :id"""),
                  {"st": new_start, "e": new_end, "t": q["total"], "pd": json.dumps(q), "now": now, "id": booking_id})
        b = _load(c, booking_id)
    return booking_dict(b, now)


def cancel(engine: Engine, user: CurrentUser, booking_id: int, at: datetime | None = None) -> dict:
    """Driver, or the owner of the place. Only upcoming bookings."""
    now = now_naive(at)
    with engine.begin() as c:
        b = _load(c, booking_id, lock=True)
        if user.id not in (b["driver_id"], b["owner_id"]):
            raise HTTPException(403, "Not your booking")
        ph = phase(b, now)
        if ph == "current":
            raise HTTPException(409, "A booking in progress can't be cancelled")
        if ph != "upcoming":
            raise HTTPException(409, f"A {ph} booking can't be cancelled")
        c.execute(text("UPDATE bookings SET status = 'cancelled', updated_at = :now WHERE id = :id"),
                  {"now": now, "id": booking_id})
        b = _load(c, booking_id)
    return booking_dict(b, now)


def get(engine: Engine, user: CurrentUser, booking_id: int, at: datetime | None = None) -> dict:
    now = now_naive(at)
    with engine.connect() as c:
        b = _load(c, booking_id)
        if user.id not in (b["driver_id"], b["owner_id"]):
            raise HTTPException(403, "Not your booking")
        photo = (photos_for(c, slot_ids=[b["slot_id"]]).get(b["slot_id"]) or [{}])[0].get("url")
    return booking_dict(b, now, photo)


def list_for(engine: Engine, *, driver_id: int | None = None, owner_id: int | None = None, when: str | None = None,
             at: datetime | None = None) -> dict:
    """Grouped lists. when = upcoming | current | past | today | None (all)."""
    now = now_naive(at)
    where, params = ("b.driver_id = :u", {"u": driver_id}) if driver_id else ("s.owner_id = :u", {"u": owner_id})
    with engine.connect() as c:
        rows = [dict(r) for r in c.execute(text(BOOKING_SELECT + f" WHERE {where} ORDER BY b.start_time DESC LIMIT 300"),
                                           params).mappings().all()]
        photos = photos_for(c, slot_ids=list({r["slot_id"] for r in rows}))
    groups: dict[str, list] = {"current": [], "upcoming": [], "past": []}
    for r in rows:
        d = booking_dict(r, now, (photos.get(r["slot_id"]) or [{}])[0].get("url"))
        if when == "today" and not (r["start_time"].date() <= now.date() <= r["end_time"].date()):
            continue
        groups["past" if d["phase"] in ("past", "cancelled") else d["phase"]].append(d)
    groups["upcoming"].reverse()            # soonest first
    if when in groups:
        return {when: groups[when]}
    return groups
