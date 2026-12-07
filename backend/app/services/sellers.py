"""Seller console: apply -> admin approves -> manage the place, rates, bookings, earnings.

Status for a user: none -> pending -> approved | rejected (rejected can edit and resubmit).
Approval creates the parking_slots row (type garage, or private_parking for every other business type)
and moves the application photos to it. One place per seller.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from app.security import CurrentUser
from app.services import bookings as bk
from app.services.park_check import photo_url
from app.services.slots import (SLOT_COLS, days_to_str, get_slot, hours_fields, hours_text, min_to_hhmm, now_naive,
                                parse_days, photos_for, place_dict, point_json, store_photos, unlink_quietly, MAX_PHOTOS)

BUSINESS_TYPES = ("garage", "hotel", "motel", "restaurant", "mall", "office", "residential", "other")
APP_COLS = ("id, user_id, status, contact_name, phone, email, business_name, business_type, business_type_other, "
            "address, lat, lng, total_slots, description, rules_text, is_24h, open_min, close_min, open_days, "
            "price_per_hour, price_per_day, agreed, review_note, reviewed_at, slot_id, created_at, updated_at")


def app_dict(a: dict, photos: list[dict]) -> dict:
    out = {k: a[k] for k in ("id", "user_id", "status", "contact_name", "phone", "email", "business_name",
                             "business_type", "business_type_other", "address", "lat", "lng", "total_slots",
                             "description", "rules_text", "review_note", "slot_id")}
    out.update({"is_24h": bool(a["is_24h"]), "open_time": min_to_hhmm(a["open_min"]),
                "close_time": min_to_hhmm(a["close_min"]), "open_days": sorted(parse_days(a["open_days"])),
                "hours_text": hours_text(a),
                "price_per_hour": float(a["price_per_hour"]),
                "price_per_day": float(a["price_per_day"]) if a["price_per_day"] is not None else None,
                "submitted_at": a["created_at"].isoformat(),
                "reviewed_at": a["reviewed_at"].isoformat() if a["reviewed_at"] else None,
                "photos": photos})
    return out


def _validate(d: dict) -> dict:
    if d["business_type"] not in BUSINESS_TYPES:
        raise HTTPException(422, f"business_type must be one of {BUSINESS_TYPES}")
    if d["business_type"] == "other" and not (d.get("business_type_other") or "").strip():
        raise HTTPException(422, "Tell us what kind of place it is")
    if not d.get("agreed"):
        raise HTTPException(422, "Please confirm you are allowed to rent these parking spaces")
    if d.get("price_per_day") is not None and d["price_per_hour"] is not None and \
            Decimal(str(d["price_per_day"])) < Decimal(str(d["price_per_hour"])):
        raise HTTPException(422, "The daily price can't be lower than the hourly price")
    hours = hours_fields(d["is_24h"], d.get("open_time"), d.get("close_time"))
    return {**hours, "open_days": days_to_str(d.get("open_days"))}


def _latest_app(c: Connection, user_id: int) -> dict | None:
    r = c.execute(text(f"SELECT {APP_COLS} FROM seller_applications WHERE user_id = :u ORDER BY id DESC LIMIT 1"),
                  {"u": user_id}).mappings().first()
    return dict(r) if r else None


# ------------------------------------------------------------------ applicant
def status(engine: Engine, user: CurrentUser) -> dict:
    with engine.connect() as c:
        a = _latest_app(c, user.id)
        if not a:
            return {"status": "none", "application": None, "place": None,
                    "message": "Rent out the parking at your place: set it up and we'll review it."}
        app_out = app_dict(a, photos_for(c, application_id=a["id"]).get(a["id"], []))
        place = None
        if a["status"] == "approved" and a["slot_id"]:
            s = get_slot(c, a["slot_id"])
            place = place_dict(s, photos_for(c, slot_ids=[s["id"]]).get(s["id"], []), now_naive())
    msg = {"pending": "Thanks! Your place is under review. We'll unlock your seller console once it's approved.",
           "approved": "Your place is live.",
           "rejected": f"Not approved: {a['review_note'] or 'no reason given'}. Edit and resubmit."}[a["status"]]
    return {"status": a["status"], "application": app_out, "place": place, "message": msg}


def apply(engine: Engine, user: CurrentUser, d: dict, photos: list[bytes]) -> dict:
    extra = _validate(d)
    if not photos:
        raise HTTPException(422, "Add at least one photo of the parking spaces")
    now = now_naive()
    with engine.begin() as c:
        last = _latest_app(c, user.id)
        if last and last["status"] in ("pending", "approved"):
            raise HTTPException(409, f"You already have an application that is {last['status']}")
        aid = c.execute(text("""
            INSERT INTO seller_applications (user_id, status, contact_name, phone, email, business_name, business_type,
                business_type_other, address, lat, lng, total_slots, description, rules_text, is_24h, open_min, close_min,
                open_days, price_per_hour, price_per_day, agreed, created_at, updated_at)
            VALUES (:u, 'pending', :cn, :ph, :em, :bn, :bt, :bto, :addr, :lat, :lng, :tot, :desc, :rules, :h24, :o, :cl,
                :days, :pph, :ppd, 1, :now, :now)"""), {
            "u": user.id, "cn": d["contact_name"], "ph": d["phone"], "em": d["email"], "bn": d.get("business_name"),
            "bt": d["business_type"], "bto": d.get("business_type_other"), "addr": d["address"], "lat": d["lat"],
            "lng": d["lng"], "tot": d["total_slots"], "desc": d.get("description"), "rules": d.get("rules_text"),
            "h24": extra["is_24h"], "o": extra["open_min"], "cl": extra["close_min"], "days": extra["open_days"],
            "pph": d["price_per_hour"], "ppd": d.get("price_per_day"), "now": now}).lastrowid
        store_photos(c, photos, application_id=aid)
    return status(engine, user)


def resubmit(engine: Engine, user: CurrentUser, d: dict, photos: list[bytes]) -> dict:
    """Edit a rejected application and send it again. New photos replace the old ones."""
    extra = _validate(d)
    now = now_naive()
    with engine.begin() as c:
        a = _latest_app(c, user.id)
        if not a or a["status"] != "rejected":
            raise HTTPException(409, "Only a rejected application can be resubmitted")
        c.execute(text("""
            UPDATE seller_applications SET status = 'pending', contact_name = :cn, phone = :ph, email = :em,
                business_name = :bn, business_type = :bt, business_type_other = :bto, address = :addr, lat = :lat,
                lng = :lng, total_slots = :tot, description = :desc, rules_text = :rules, is_24h = :h24, open_min = :o,
                close_min = :cl, open_days = :days, price_per_hour = :pph, price_per_day = :ppd, review_note = NULL,
                reviewed_at = NULL, reviewed_by = NULL, updated_at = :now WHERE id = :id"""), {
            "cn": d["contact_name"], "ph": d["phone"], "em": d["email"], "bn": d.get("business_name"),
            "bt": d["business_type"], "bto": d.get("business_type_other"), "addr": d["address"], "lat": d["lat"],
            "lng": d["lng"], "tot": d["total_slots"], "desc": d.get("description"), "rules": d.get("rules_text"),
            "h24": extra["is_24h"], "o": extra["open_min"], "cl": extra["close_min"], "days": extra["open_days"],
            "pph": d["price_per_hour"], "ppd": d.get("price_per_day"), "now": now, "id": a["id"]})
        if photos:
            old = c.execute(text("SELECT path FROM parking_slot_photos WHERE application_id = :a"), {"a": a["id"]}).scalars().all()
            c.execute(text("DELETE FROM parking_slot_photos WHERE application_id = :a"), {"a": a["id"]})
            for p in old:
                unlink_quietly(p)
            store_photos(c, photos, application_id=a["id"])
    return status(engine, user)


# ------------------------------------------------------------------ admin
def admin_list(engine: Engine, status_filter: str | None = "pending") -> list[dict]:
    with engine.connect() as c:
        q = f"SELECT {APP_COLS} FROM seller_applications" + (" WHERE status = :s" if status_filter else "") + " ORDER BY id"
        rows = [dict(r) for r in c.execute(text(q), {"s": status_filter}).mappings().all()]
        return [app_dict(a, photos_for(c, application_id=a["id"]).get(a["id"], [])) for a in rows]


def approve(engine: Engine, app_id: int, admin_id: int | None, note: str | None = None) -> dict:
    now = now_naive()
    with engine.begin() as c:
        a = c.execute(text(f"SELECT {APP_COLS} FROM seller_applications WHERE id = :id FOR UPDATE"),
                      {"id": app_id}).mappings().first()
        if not a:
            raise HTTPException(404, "Application not found")
        if a["status"] != "pending":
            raise HTTPException(409, f"Application is {a['status']}, not pending")
        name = a["business_name"] or f"{a['contact_name']}'s parking"
        sid = c.execute(text("""
            INSERT INTO parking_slots (type, owner_id, application_id, name, business_name, business_type,
                business_type_other, phone, email, address, description, rules_text, lat, lng, location, total_slots,
                price_per_hour, price_per_day, is_24h, open_min, close_min, open_days, is_open, is_active, created_at, updated_at)
            VALUES (:t, :o, :a, :n, :bn, :bt, :bto, :ph, :em, :addr, :desc, :rules, :lat, :lng, ST_GeomFromGeoJSON(:pt),
                :tot, :pph, :ppd, :h24, :om, :cm, :days, 1, 1, :now, :now)"""), {
            "t": "garage" if a["business_type"] == "garage" else "private_parking", "o": a["user_id"], "a": app_id,
            "n": name, "bn": a["business_name"], "bt": a["business_type"], "bto": a["business_type_other"],
            "ph": a["phone"], "em": a["email"], "addr": a["address"], "desc": a["description"], "rules": a["rules_text"],
            "lat": a["lat"], "lng": a["lng"], "pt": point_json(a["lat"], a["lng"]), "tot": a["total_slots"],
            "pph": a["price_per_hour"], "ppd": a["price_per_day"], "h24": a["is_24h"], "om": a["open_min"],
            "cm": a["close_min"], "days": a["open_days"], "now": now}).lastrowid
        c.execute(text("UPDATE parking_slot_photos SET slot_id = :s WHERE application_id = :a"), {"s": sid, "a": app_id})
        c.execute(text("""UPDATE seller_applications SET status = 'approved', slot_id = :s, review_note = :n,
                          reviewed_by = :by, reviewed_at = :now, updated_at = :now WHERE id = :id"""),
                  {"s": sid, "n": note, "by": admin_id, "now": now, "id": app_id})
    return {"application_id": app_id, "status": "approved", "slot_id": sid}


def reject(engine: Engine, app_id: int, admin_id: int | None, reason: str) -> dict:
    if not reason or not reason.strip():
        raise HTTPException(422, "Give a reason so the applicant can fix it")
    now = now_naive()
    with engine.begin() as c:
        st = c.execute(text("SELECT status FROM seller_applications WHERE id = :id FOR UPDATE"), {"id": app_id}).scalar()
        if st is None:
            raise HTTPException(404, "Application not found")
        if st != "pending":
            raise HTTPException(409, f"Application is {st}, not pending")
        c.execute(text("""UPDATE seller_applications SET status = 'rejected', review_note = :n, reviewed_by = :by,
                          reviewed_at = :now, updated_at = :now WHERE id = :id"""),
                  {"n": reason.strip(), "by": admin_id, "now": now, "id": app_id})
    return {"application_id": app_id, "status": "rejected", "reason": reason.strip()}


# ------------------------------------------------------------------ seller console (approved only)
def _my_place(c: Connection, user: CurrentUser, lock: bool = False) -> dict:
    sid = c.execute(text("SELECT id FROM parking_slots WHERE owner_id = :u AND is_active = 1 ORDER BY id LIMIT 1"),
                    {"u": user.id}).scalar()
    if not sid:
        raise HTTPException(403, "Your seller console unlocks after your place is approved")
    return get_slot(c, sid, lock=lock)


def get_place(engine: Engine, user: CurrentUser) -> dict:
    with engine.connect() as c:
        s = _my_place(c, user)
        return place_dict(s, photos_for(c, slot_ids=[s["id"]]).get(s["id"], []), now_naive())


EDITABLE = ("name", "business_name", "phone", "email", "address", "description", "rules_text", "total_slots",
            "price_per_hour", "price_per_day", "is_open")


def update_place(engine: Engine, user: CurrentUser, d: dict) -> dict:
    now = now_naive()
    with engine.begin() as c:
        s = _my_place(c, user, lock=True)
        sets = {k: d[k] for k in EDITABLE if k in d}
        if "is_open" in sets:
            sets["is_open"] = int(sets["is_open"])
        if {"is_24h", "open_time", "close_time"} & d.keys():
            sets.update(hours_fields(d.get("is_24h", bool(s["is_24h"])),
                                     d.get("open_time", min_to_hhmm(s["open_min"])),
                                     d.get("close_time", min_to_hhmm(s["close_min"]))))
        if "open_days" in d:
            sets["open_days"] = days_to_str(d["open_days"])
        pph = sets.get("price_per_hour", s["price_per_hour"])
        ppd = sets.get("price_per_day", s["price_per_day"])
        if pph is not None and ppd is not None and Decimal(str(ppd)) < Decimal(str(pph)):
            raise HTTPException(422, "The daily price can't be lower than the hourly price")
        if "lat" in d or "lng" in d:
            lat, lng = d.get("lat", s["lat"]), d.get("lng", s["lng"])
            sets.update({"lat": lat, "lng": lng})
            c.execute(text("UPDATE parking_slots SET location = ST_GeomFromGeoJSON(:pt) WHERE id = :id"),
                      {"pt": point_json(lat, lng), "id": s["id"]})
        if sets:
            sets["updated_at"] = now
            c.execute(text(f"UPDATE parking_slots SET {', '.join(f'{k} = :{k}' for k in sets)} WHERE id = :id"),
                      {**sets, "id": s["id"]})
        s = get_slot(c, s["id"])
        return place_dict(s, photos_for(c, slot_ids=[s["id"]]).get(s["id"], []), now)


def add_photos(engine: Engine, user: CurrentUser, photos: list[bytes]) -> dict:
    with engine.begin() as c:
        s = _my_place(c, user)
        n = c.execute(text("SELECT COUNT(*) FROM parking_slot_photos WHERE slot_id = :s"), {"s": s["id"]}).scalar()
        if n + len(photos) > MAX_PHOTOS:
            raise HTTPException(422, f"At most {MAX_PHOTOS} photos (you have {n})")
        store_photos(c, photos, slot_id=s["id"], start_order=n)
    return get_place(engine, user)


def delete_photo(engine: Engine, user: CurrentUser, photo_id: int) -> dict:
    with engine.begin() as c:
        s = _my_place(c, user)
        path = c.execute(text("SELECT path FROM parking_slot_photos WHERE id = :p AND slot_id = :s"),
                         {"p": photo_id, "s": s["id"]}).scalar()
        if not path:
            raise HTTPException(404, "Photo not found")
        n = c.execute(text("SELECT COUNT(*) FROM parking_slot_photos WHERE slot_id = :s"), {"s": s["id"]}).scalar()
        if n <= 1:
            raise HTTPException(409, "Keep at least one photo")
        c.execute(text("DELETE FROM parking_slot_photos WHERE id = :p"), {"p": photo_id})
    unlink_quietly(path)
    return get_place(engine, user)


def seller_bookings(engine: Engine, user: CurrentUser, when: str | None, at: datetime | None = None) -> dict:
    with engine.connect() as c:
        _my_place(c, user)
    return bk.list_for(engine, owner_id=user.id, when=when, at=at)


def mark_arrived(engine: Engine, user: CurrentUser, booking_id: int, at: datetime | None = None) -> dict:
    now = now_naive(at)
    with engine.begin() as c:
        b = bk._load(c, booking_id, lock=True)
        if b["owner_id"] != user.id:
            raise HTTPException(403, "Not a booking at your place")
        ph = bk.phase(b, now)
        if b["status"] != "booked" or ph not in ("upcoming", "current"):
            raise HTTPException(409, "Only booked, not-yet-arrived bookings can be marked arrived")
        if ph == "upcoming" and b["start_time"] - now > timedelta(minutes=30):
            raise HTTPException(409, "Too early: arrival can be marked from 30 minutes before the start")
        c.execute(text("UPDATE bookings SET status = 'arrived', updated_at = :now WHERE id = :id"),
                  {"now": now, "id": booking_id})
        b = bk._load(c, booking_id)
    return bk.booking_dict(b, now)


def earnings(engine: Engine, user: CurrentUser, period: str = "day", at: datetime | None = None) -> dict:
    """Earned = non-cancelled bookings that have ended. Upcoming = booked but not ended yet."""
    now = now_naive(at)
    if period == "day":
        fmt, since, n = "%Y-%m-%d", (now - timedelta(days=29)).replace(hour=0, minute=0, second=0), 30
    else:
        fmt, since, n = "%Y-%m", (now.replace(day=1) - timedelta(days=330)).replace(day=1, hour=0, minute=0, second=0), 12
    with engine.connect() as c:
        s = _my_place(c, user)
        rows = c.execute(text(f"""
            SELECT DATE_FORMAT(end_time, '{fmt}') AS k, SUM(total_amount) AS amt, COUNT(*) AS n
            FROM bookings WHERE slot_id = :s AND status <> 'cancelled' AND end_time <= :now AND end_time >= :since
            GROUP BY k"""), {"s": s["id"], "now": now, "since": since}).mappings().all()
        totals = c.execute(text("""
            SELECT COALESCE(SUM(CASE WHEN end_time <= :now THEN total_amount END), 0) AS earned,
                   COALESCE(SUM(CASE WHEN end_time <= :now AND DATE(end_time) = DATE(:now) THEN total_amount END), 0) AS today,
                   COALESCE(SUM(CASE WHEN end_time <= :now AND DATE_FORMAT(end_time, '%Y-%m') = DATE_FORMAT(:now, '%Y-%m')
                                THEN total_amount END), 0) AS month,
                   COALESCE(SUM(CASE WHEN end_time > :now THEN total_amount END), 0) AS upcoming,
                   COALESCE(SUM(end_time <= :now), 0) AS completed
            FROM bookings WHERE slot_id = :s AND status <> 'cancelled'"""), {"s": s["id"], "now": now}).mappings().one()
    by_key = {r["k"]: (float(r["amt"]), int(r["n"])) for r in rows}
    series = []
    for i in range(n):
        if period == "day":
            d = (now - timedelta(days=n - 1 - i)).strftime(fmt)
        else:
            y, m = now.year, now.month - (n - 1 - i)
            while m <= 0:
                y, m = y - 1, m + 12
            d = f"{y}-{m:02d}"
        amt, cnt = by_key.get(d, (0.0, 0))
        series.append({"period": d, "amount": amt, "bookings": cnt})
    money = lambda v: f"${Decimal(v):.2f}"  # noqa: E731
    return {"period": period, "series": series,
            "today": float(totals["today"]), "this_month": float(totals["month"]), "all_time": float(totals["earned"]),
            "upcoming": float(totals["upcoming"]), "completed_bookings": int(totals["completed"]),
            "today_text": money(totals["today"]), "this_month_text": money(totals["month"]),
            "all_time_text": money(totals["earned"]), "upcoming_text": money(totals["upcoming"])}
