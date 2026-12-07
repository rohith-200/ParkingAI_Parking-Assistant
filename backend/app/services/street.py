"""Tab 3: share an empty street parking spot.

Step 1  upload_photo(photo, gps, analyze=True|False)
        - analyze=False: "Enter details myself" -> just stores the photo
        - analyze=True:  "Let AI analyze" -> VLM fills the same 5 answers, user reviews them
Step 2  save(photo_id, gps, answers) -> rules check -> parking_slots row, type street_parking_slot
        Refused when: no-parking zone, in front of a driveway, or illegal right now (e.g. red curb, sweeping).
Shown in Find while uploaded / confirmed free in the last STREET_WINDOW_MINUTES (default 20).
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.config import get_settings
from app.rules.context import lookup
from app.rules.engine import DriverOptions, VisionHints, evaluate
from app.services import meters
from app.services.park_check import analyze_photo, photo_url, save_photo
from app.services.slots import (NOT_SHAREABLE, SHAREABLE_COLORS, SLOT_COLS, get_slot, now_naive, point_json,
                                street_dict)

PHOTO_ID = re.compile(r"^[0-9a-f]{32}$")
PAINTED = {"red", "yellow", "white", "green", "blue"}
log = logging.getLogger(__name__)
DETAIL_KEYS = ("cars_fit", "spot_colors", "meter_seen", "no_parking_zone", "driveway")


def check_spaces(engine: Engine, lat: float, lng: float, colors: list[str], now: datetime,
                 signs: list | None = None, hydrant: bool = False) -> dict[str, object]:
    """City rules for each distinct space color. Blue spaces are checked for a placard holder
    (sweeping, tow-away etc. still apply to them); grey/green spaces for any driver."""
    ctx = lookup(engine, lat, lng, on_date=now.date())
    out = {}
    for color in dict.fromkeys(colors):
        hints = VisionHints(curb_color=color, curb_painted=color in PAINTED, curb_confidence=1.0,
                            parking_signs=signs or [], fire_hydrant=hydrant)
        out[color] = evaluate(ctx, now, vision=hints, opts=DriverOptions(disabled_placard=(color == "blue")))
    return out


def main_color(colors: list[str]) -> str:
    """The color shown on the card: the first regular space, else blue."""
    return next((c for c in colors if c != "blue"), colors[0] if colors else "unknown")


def _paths(photo_id: str) -> tuple[Path, Path]:
    if not PHOTO_ID.match(photo_id or ""):
        raise HTTPException(422, "Invalid photo_id")
    folder = Path(get_settings().upload_dir) / "street"
    return folder / f"{photo_id}.jpg", folder / f"{photo_id}.json"


def _rules(f) -> dict:
    if f is None:
        return {"verdict": "unsure", "confidence": "low", "street": None, "leave_by_text": None, "can_park_from_text": None,
                "hourly_rate_text": None, "pay_until_text": None, "reasons": [], "warnings": ["City rules could not be checked"]}
    return {"verdict": f.verdict, "confidence": f.confidence, "street": f.street, "leave_by_text": f.leave_by_text,
            "can_park_from_text": f.can_park_from_text, "hourly_rate_text": f.hourly_rate_text,
            "pay_until_text": f.pay_until_text, "reasons": f.reasons, "warnings": f.warnings}


def ai_details(spot) -> dict:
    """Map the VLM analysis onto the same 5 questions the user would answer."""
    painted = [s for s in spot.slots if s.curb_painted and s.curb_color in PAINTED]
    best = max(painted, key=lambda s: s.confidence, default=None)
    if best:
        color = best.curb_color
    elif spot.slots:
        color = "grey" if any(s.curb_color == "grey" for s in spot.slots) else "unknown"
    else:
        color = "unknown"
    spot_colors = [(sl.curb_color if sl.curb_painted and sl.curb_color in PAINTED
                    else ("grey" if sl.curb_color == "grey" or not sl.curb_painted else "unknown")) for sl in spot.slots]
    if len(spot_colors) < spot.empty_slots:          # model counted more spaces than it described
        spot_colors += [main_color(spot_colors) if spot_colors else color] * (spot.empty_slots - len(spot_colors))
    kinds = {s.kind for s in spot.parking_signs()}
    # The VLM invents no-stopping / tow-away signs (see report), so never answer "yes" for the user:
    # flag it as "not_sure" and let them confirm.
    npz = "not_sure" if kinds & {"no_stopping", "tow_away"} else "no"
    return {"cars_fit": len(spot_colors), "curb_color": main_color(spot_colors) if spot_colors else color,
            "spot_colors": spot_colors, "meter_seen": spot.parking_meter_visible,
            "no_parking_zone": npz, "driveway": spot.driveway}


def upload_photo(engine: Engine, photo: bytes, lat: float, lng: float, analyze: bool, at: datetime | None = None) -> dict:
    now = now_naive(at)
    path = save_photo(photo, "street")
    photo_id = Path(path).stem
    meta = {"lat": lat, "lng": lng, "uploaded_at": now.isoformat(), "analysis": None, "ai": None, "error": None}
    out = {"photo_id": photo_id, "photo_url": photo_url(path), "analyzed": analyze, "ai": None, "ai_error": None}
    if analyze:
        spot, hints, model, err, ms = analyze_photo(photo)
        meta.update({"analysis": spot.model_dump() if spot else None, "error": err, "model": model})
        out["ai_error"], out["timings_ms"] = err, {"vlm": ms}
        if spot:
            meta["ai"] = ai_details(spot)
            out["ai"] = meta["ai"]
            out["ai_scene"] = spot.scene_description
            out["is_street_parking_photo"] = spot.is_street_parking_photo
            colors = meta["ai"]["spot_colors"] or ["grey"]
            by_color = check_spaces(engine, lat, lng, colors, now, hints.parking_signs if hints else None,
                                    bool(hints and hints.fire_hydrant))
            main = main_color(colors)
            out["rules"] = _rules(by_color[main])
            out["rules_by_color"] = {c: _rules(f) for c, f in by_color.items()}
    # city meters on this side of the block (from GPS only); the app shows them when a meter is seen
    out["meters"] = meters.candidates(engine, lat, lng, now)
    Path(path).with_suffix(".json").write_text(json.dumps(meta))
    return out


def save(engine: Engine, user_id: int, photo_id: str, lat: float, lng: float, d: dict, at: datetime | None = None) -> dict:
    now = now_naive(at)
    jpg, meta_path = _paths(photo_id)
    if not jpg.exists():
        raise HTTPException(404, "Photo not found: upload it first")
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    if d["no_parking_zone"] == "yes":
        raise HTTPException(422, "Not shared: you said it is a no-parking zone")
    if d["driveway"]:
        raise HTTPException(422, "Not shared: parking in front of a driveway or home entrance is not allowed")

    colors = list(d.get("spot_colors") or [d["curb_color"]] * d["cars_fit"])
    if len(colors) != d["cars_fit"]:
        raise HTTPException(422, f"Give one curb color per space ({d['cars_fit']} spaces, {len(colors)} colors)")
    bad = [c for c in dict.fromkeys(colors) if c not in SHAREABLE_COLORS]
    if bad:
        raise HTTPException(422, "Not shared: " + "; ".join(NOT_SHAREABLE.get(c, c) for c in bad)
                            + ". Only unpainted, green and blue (disabled placard) spaces can be shared.")
    d = {**d, "spot_colors": colors, "curb_color": main_color(colors)}
    # Meter: never blocks sharing. Use the picked (or suggested) city meter when it can be found;
    # otherwise the spot is saved with meter_seen = true and no meter details.
    meter = None
    if d["meter_seen"]:
        try:
            if d.get("meter_post_id"):
                meter = meters.get(engine, d["meter_post_id"], lat, lng, now)
            if meter is None:
                lane = meters.candidates(engine, lat, lng, now)
                meter = next((m for m in lane if m["suggested"]), None)
        except Exception:  # noqa: BLE001 - meter details are optional
            log.exception("meter lookup failed at %s,%s", lat, lng)
            meter = None

    ai = meta.get("ai")
    if ai and "spot_colors" not in ai:                       # uploads analyzed before per-space colors
        ai = {**ai, "spot_colors": [ai.get("curb_color")] * (ai.get("cars_fit") or 1)}
    source = "user" if not ai else ("ai" if all(ai.get(k) == d[k] for k in DETAIL_KEYS) else "ai_edited")
    analysis = meta.get("analysis") or {}
    signs = [(s.get("kind", ""), s.get("text", "")) for s in analysis.get("signs", [])
             if s.get("kind") not in ("turn_restriction", "other_traffic", "unreadable")]
    # City rules: the driver standing at the spot has the final say, so an "illegal" result is a warning, not a block.
    try:
        by_color = check_spaces(engine, lat, lng, colors, now, signs, bool(analysis.get("fire_hydrant_visible")))
    except Exception:  # noqa: BLE001
        log.exception("rules check failed at %s,%s", lat, lng)
        by_color = {}
    legal = {c: f for c, f in by_color.items() if f.verdict != "illegal"}
    facts = (by_color.get(d["curb_color"]) if d["curb_color"] in legal else next(iter(legal.values()), None)) \
        or by_color.get(d["curb_color"])
    rules_warning = None
    if by_color and not legal:
        f = next(iter(by_color.values()))
        rules_warning = "City data says parking may not be allowed here right now (" + "; ".join(f.reasons[:2]) + "). Check the signs."

    with engine.begin() as c:
        sid = c.execute(text("""
            INSERT INTO parking_slots (type, reporter_id, name, address, lat, lng, location, total_slots, cars_fit,
                curb_color, spot_colors, meter_seen, meter_post_id, meter, no_parking_zone, driveway, details_source, vlm, facts, verdict,
                status, last_seen_free_at, created_at, updated_at)
            VALUES ('street_parking_slot', :u, :name, :addr, :lat, :lng, ST_GeomFromGeoJSON(:pt), :n, :n, :cc, :sc, :meter, :mpid, :mj,
                :npz, :dw, :src, :vlm, :facts, :v, 'free', :now, :now, :now)"""), {
            "u": user_id, "name": facts.street or "Street parking", "addr": facts.street, "lat": lat, "lng": lng,
            "pt": point_json(lat, lng), "n": d["cars_fit"], "cc": d["curb_color"], "sc": json.dumps(colors), "mpid": meter["post_id"] if meter else None,
            "mj": json.dumps(meter) if meter else None, "meter": int(d["meter_seen"]),
            "npz": d["no_parking_zone"], "dw": int(d["driveway"]), "src": source,
            "vlm": json.dumps(analysis) if analysis else None, "facts": facts.model_dump_json() if facts else None, "v": facts.verdict if facts else "unsure",
            "now": now}).lastrowid
        c.execute(text("INSERT INTO parking_slot_photos (slot_id, path, sort_order, created_at) VALUES (:s, :p, 0, :now)"),
                  {"s": sid, "p": str(jpg), "now": now})
        s = get_slot(c, sid)
    out = street_dict(s, photo_url(str(jpg)), now)
    out["rules"] = _rules(facts)
    out["rules_by_color"] = {c: _rules(f) for c, f in by_color.items()}
    out["rules_warning"] = rules_warning
    out["meter_note"] = None if not d["meter_seen"] else (
        f"Meter {meter['post_id']}: {meter['now_text']}" if meter else "Parking meter at this spot")
    out["visible_minutes"] = get_settings().street_window_minutes
    return out


def feedback(engine: Engine, slot_id: int, user_id: int, value: str, at: datetime | None = None) -> dict:
    now = now_naive(at)
    window = timedelta(minutes=get_settings().street_window_minutes)
    with engine.begin() as c:
        s = get_slot(c, slot_id, lock=True)
        if s["type"] != "street_parking_slot":
            raise HTTPException(422, "Feedback is only for street spots")
        if s["status"] == "taken" or (s["last_seen_free_at"] or s["created_at"]) < now - window:
            raise HTTPException(409, "This spot is no longer listed")
        c.execute(text("INSERT INTO spot_feedback (slot_id, user_id, value, created_at) VALUES (:s, :u, :v, :now)"),
                  {"s": slot_id, "u": user_id, "v": value, "now": now})
        if value == "taken":
            c.execute(text("UPDATE parking_slots SET status = 'taken', updated_at = :now WHERE id = :id"),
                      {"id": slot_id, "now": now})
        else:
            c.execute(text("""UPDATE parking_slots SET confirmations = confirmations + 1, last_seen_free_at = :now,
                              updated_at = :now WHERE id = :id"""), {"id": slot_id, "now": now})
        s = get_slot(c, slot_id)
        photo = c.execute(text("SELECT path FROM parking_slot_photos WHERE slot_id = :s ORDER BY id LIMIT 1"),
                          {"s": slot_id}).scalar()
    return street_dict(s, photo_url(photo), now)
