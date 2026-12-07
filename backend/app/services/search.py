"""Tab 1: find parking near a location, now or later.

Now   (start within 10 min): street spots seen free in the last 20 min (and still legal right now)
                             + garages / private places open for the window with a free slot
Later: garages / private places only (a street spot seen now says nothing about tomorrow)
Ranking: walking distance; street spots get +20 m per minute since last seen free.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import bindparam, text
from sqlalchemy.engine import Engine

from app.config import get_settings
from app.rules.calendar import to_sf
from app.rules.context import lookup
from app.services.street import check_spaces
from app.services.slots import (SLOT_COLS, check_open, free_slots, naive, now_naive, photos_for, place_dict,
                                point_json, price_quote, street_dict)

TYPES = {"street": "street_parking_slot", "garage": "garage", "private": "private_parking"}
NOW_SLACK = timedelta(minutes=10)
AGE_PENALTY_M_PER_MIN = 20
PAINTED = {"red", "yellow", "white", "green", "blue"}


def _box(lat: float, lng: float, meters: float) -> str:
    import json
    dlat = meters / 110_540
    dlng = meters / (111_320 * math.cos(math.radians(lat)))
    ring = [[lng - dlng, lat - dlat], [lng + dlng, lat - dlat], [lng + dlng, lat + dlat],
            [lng - dlng, lat + dlat], [lng - dlng, lat - dlat]]
    return json.dumps({"type": "Polygon", "coordinates": [ring]})


def search(engine: Engine, lat: float, lng: float, radius_m: int = 1000, start: datetime | None = None,
           end: datetime | None = None, types: tuple[str, ...] = ("street", "garage", "private"),
           at: datetime | None = None) -> dict:
    now = now_naive(at)
    start = naive(start) if start else now
    end = naive(end) if end else start + timedelta(hours=1)
    if end <= start:
        raise HTTPException(422, "End time must be after start time")
    is_now = start <= now + NOW_SLACK
    if not is_now and start < now:
        raise HTTPException(422, "Start time is in the past")
    window = timedelta(minutes=get_settings().street_window_minutes)
    p = {"p": point_json(lat, lng), "box": _box(lat, lng, radius_m), "r": radius_m}
    items: list[dict] = []
    hidden_not_legal = 0

    with engine.connect() as c:
        if is_now and "street" in types:
            rows = c.execute(text(f"""
                SELECT {SLOT_COLS}, ST_Distance_Sphere(location, ST_GeomFromGeoJSON(:p)) AS d
                FROM parking_slots
                WHERE type = 'street_parking_slot' AND is_active = 1 AND status = 'free'
                  AND last_seen_free_at >= :since AND created_at <= :now
                  AND MBRIntersects(location, ST_GeomFromGeoJSON(:box))
                  AND ST_Distance_Sphere(location, ST_GeomFromGeoJSON(:p)) <= :r
                ORDER BY d LIMIT 40"""), {**p, "since": now - window, "now": now}).mappings().all()
            street_rows = [dict(r) for r in rows]
            photos = photos_for(c, slot_ids=[r["id"] for r in street_rows])
        else:
            street_rows, photos = [], {}

        place_types = [TYPES[t] for t in types if t != "street"]
        places = []
        if place_types:
            rows = c.execute(text(f"""
                SELECT {SLOT_COLS}, ST_Distance_Sphere(location, ST_GeomFromGeoJSON(:p)) AS d
                FROM parking_slots
                WHERE type IN :types AND is_active = 1 AND is_open = 1
                  AND MBRIntersects(location, ST_GeomFromGeoJSON(:box))
                  AND ST_Distance_Sphere(location, ST_GeomFromGeoJSON(:p)) <= :r
                ORDER BY d LIMIT 60""").bindparams(bindparam("types", expanding=True)),
                {**p, "types": place_types}).mappings().all()
            for r in rows:
                r = dict(r)
                if check_open(r, start, end):
                    continue
                free = free_slots(c, r, start, end)
                if free < 1:
                    continue
                places.append((r, free))
            photos.update(photos_for(c, slot_ids=[r["id"] for r, _ in places]))

    for r in street_rows:   # re-check the rules now: a spot shared at 5:50 AM is a sweeping zone at 6:05
        ph = photos.get(r["id"], [])
        item = street_dict(r, ph[0]["url"] if ph else None, now, distance_m=float(r["d"]))
        by_color = check_spaces(engine, r["lat"], r["lng"], item["spot_colors"] or ["grey"], to_sf(now))
        legal = [c for c, x in by_color.items() if x.verdict != "illegal"]
        if not legal:
            hidden_not_legal += 1
            continue
        f = by_color[next((c for c in legal if c != "blue"), legal[0])]
        item.update({"kind": "street",
                     "available_text": ("Disabled placard only - " if item["placard_only"] else "Available - ")
                                       + item["seen_text"].lower(),
                     "verdict_now": f.verdict, "leave_by_text": f.leave_by_text, "hourly_rate_text": f.hourly_rate_text,
                     "score": round(float(r["d"]) + AGE_PENALTY_M_PER_MIN * item["minutes_ago"])})
        items.append(item)

    for r, free in places:
        item = place_dict(r, photos.get(r["id"], []), now, distance_m=float(r["d"]))
        q = price_quote(r, start, end)
        item.update({"kind": "garage" if r["type"] == "garage" else "private", "free_slots": free,
                     "quote": q, "available_text": f"{free} of {r['total_slots']} free - {q['total_text']} for your time",
                     "score": round(float(r["d"]))})
        items.append(item)

    items.sort(key=lambda i: i["score"])
    return {
        "mode": "now" if is_now else "later", "start": start.isoformat(), "end": end.isoformat(),
        "radius_m": radius_m, "count": len(items), "hidden_not_legal_now": hidden_not_legal,
        "street_note": None if is_now else "Street spots are only shown when you park now",
        "items": items,
    }
