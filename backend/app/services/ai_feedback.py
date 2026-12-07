"""Learning from user corrections of the photo AI (Upload tab).

Every shared street spot that was analyzed by the VLM keeps two answers for the same 5 questions:
  - what the AI said      (uploads/street/<photo>.json "ai", or recomputed from parking_slots.vlm)
  - what the user saved   (parking_slots.cars_fit, curb_color, meter_seen, no_parking_zone, driveway)
The user's answer is the label. From these pairs we:
  1. measure the AI per question (accuracy, curb color confusion, cars_fit error)   -> report + app hints
  2. export a dataset (image + AI answer + user answer) for prompt tuning or fine-tuning later
We do NOT retrain the model online: a handful of unchecked user answers is too little and too noisy
to change a 27B model's weights, and a bad label would silently make every later answer worse.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.services.prompts import SpotAnalysis

FIELDS = ("cars_fit", "curb_color", "spot_colors", "meter_seen", "no_parking_zone", "driveway")
LABELS = {"cars_fit": "How many cars fit", "curb_color": "Curb color (main)", "spot_colors": "Color of each space", "meter_seen": "Meter seen",
          "no_parking_zone": "No-parking zone", "driveway": "Driveway / home entrance"}
MIN_SAMPLES = 5          # below this the app shows no "often wrong" hint
WEAK_BELOW = 0.7         # accuracy under 70% -> the app asks the user to double-check that question


def _meta(photo_path: str | None) -> dict:
    """uploads/street/<photo>.json written at upload time: the AI answers shown in the app + model name."""
    if photo_path:
        meta = Path(photo_path).with_suffix(".json")
        try:
            return json.loads(meta.read_text())
        except (OSError, ValueError):
            pass
    return {}


def _ai_answers(meta: dict, vlm: dict | None) -> dict | None:
    """The exact answers the app showed, else recomputed from the stored VLM analysis."""
    if meta.get("ai"):
        return meta["ai"]
    if vlm:
        from app.services.street import ai_details   # local import: street imports a lot
        try:
            return ai_details(SpotAnalysis.model_validate(vlm))
        except Exception:  # noqa: BLE001 - old / partial analyses
            return None
    return None


def pairs(engine: Engine) -> list[dict]:
    """One row per AI-analyzed spot that a user confirmed: AI answer vs user answer."""
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT s.id, s.created_at, s.lat, s.lng, s.cars_fit, s.curb_color, s.spot_colors, s.meter_seen, s.no_parking_zone,
                   s.driveway, s.details_source, s.vlm,
                   (SELECT p.path FROM parking_slot_photos p WHERE p.slot_id = s.id ORDER BY p.sort_order, p.id LIMIT 1) AS photo
            FROM parking_slots s
            WHERE s.type = 'street_parking_slot' AND s.details_source IN ('ai', 'ai_edited')
            ORDER BY s.id""")).mappings().all()
    out = []
    for r in rows:
        vlm = r["vlm"]
        if isinstance(vlm, str):
            vlm = json.loads(vlm)
        meta = _meta(r["photo"])
        ai = _ai_answers(meta, vlm)
        if not ai:
            continue
        sc = r["spot_colors"]
        sc = json.loads(sc) if isinstance(sc, str) else sc
        user = {"cars_fit": r["cars_fit"], "curb_color": r["curb_color"], "spot_colors": sc or [r["curb_color"]] * (r["cars_fit"] or 1), "meter_seen": bool(r["meter_seen"]),
                "no_parking_zone": r["no_parking_zone"], "driveway": bool(r["driveway"])}
        ai = {k: ai.get(k) for k in FIELDS}
        if ai["spot_colors"] is None:                      # analyzed before per-space colors existed
            ai["spot_colors"] = [ai["curb_color"]] * (ai["cars_fit"] or 1)
        out.append({"slot_id": r["id"], "created_at": r["created_at"].isoformat(), "photo": r["photo"],
                    "model": meta.get("model"), "ai": ai, "user": user,
                    "corrected": [k for k in FIELDS if ai[k] != user[k]],
                    "scene": (vlm or {}).get("scene_description", "")})
    return out


def accuracy(engine: Engine) -> dict:
    ps = pairs(engine)
    n = len(ps)
    fields = {}
    for k in FIELDS:
        right = sum(1 for p in ps if p["ai"][k] == p["user"][k])
        acc = right / n if n else None
        fields[k] = {"label": LABELS[k], "correct": right, "total": n,
                     "accuracy": round(acc, 3) if acc is not None else None,
                     "weak": bool(n >= MIN_SAMPLES and acc is not None and acc < WEAK_BELOW)}
    curb = defaultdict(Counter)                  # AI color -> user color counts
    for p in ps:
        curb[p["ai"]["curb_color"]][p["user"]["curb_color"]] += 1
    diffs = [abs((p["ai"]["cars_fit"] or 0) - (p["user"]["cars_fit"] or 0)) for p in ps]
    return {
        "samples": n,
        "fully_correct": sum(1 for p in ps if not p["corrected"]),
        "fully_correct_rate": round(sum(1 for p in ps if not p["corrected"]) / n, 3) if n else None,
        "fields": fields,
        "curb_confusion": {ai: dict(c) for ai, c in curb.items()},
        "cars_fit_mean_abs_error": round(sum(diffs) / n, 2) if n else None,
        "weak_fields": [k for k, f in fields.items() if f["weak"]],
        "note": None if n >= MIN_SAMPLES else f"Only {n} confirmed AI analyses so far; hints start at {MIN_SAMPLES}.",
    }


def export_jsonl(engine: Engine, path: Path) -> int:
    """Training/evaluation set: one JSON line per photo with the image path, AI answer, user label."""
    ps = pairs(engine)
    with path.open("w") as f:
        for p in ps:
            f.write(json.dumps({"image": p["photo"], "label": p["user"], "ai_answer": p["ai"],
                                "corrected_fields": p["corrected"], "model": p["model"],
                                "slot_id": p["slot_id"], "created_at": p["created_at"]}) + "\n")
    return len(ps)
