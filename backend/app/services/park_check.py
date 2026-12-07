"""Feature 1: "Can I park here?" - orchestrates photo -> city rules -> verdict -> explanation -> log."""
from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.config import get_settings
from app.rules.calendar import now_sf, to_sf
from app.rules.context import lookup
from app.rules.engine import DriverOptions, VisionHints, evaluate
from app.services import nebius
from app.services.explain import explain
from app.services.prompts import SPOT_SCHEMA, SpotAnalysis, spot_prompt
from app.services.training import current_lessons

log = logging.getLogger(__name__)
GPS_POOR_M = 30


def analyze_photo(photo: bytes) -> tuple[SpotAnalysis | None, VisionHints | None, str | None, str | None, int]:
    """Returns (analysis, hints, model, error, latency_ms). Never raises."""
    t0 = time.perf_counter()
    try:
        res = nebius.vlm_json(photo, spot_prompt(current_lessons()), SPOT_SCHEMA, max_tokens=1200)
        spot = SpotAnalysis.model_validate(res.data).normalized()
    except Exception as exc:  # noqa: BLE001
        log.warning("photo analysis failed: %s", exc)
        return None, None, None, str(exc)[:200], int((time.perf_counter() - t0) * 1000)
    painted = [s for s in spot.slots if s.curb_painted and s.curb_color not in ("grey", "unknown")]
    best = max(painted or spot.slots, key=lambda s: s.confidence, default=None)
    hints = VisionHints(
        curb_color=best.curb_color if best else None,
        curb_painted=bool(best and best.curb_painted),
        curb_confidence=best.confidence if best else 0.0,
        parking_signs=[(s.kind, s.text) for s in spot.parking_signs()],
        fire_hydrant=spot.fire_hydrant_visible,
        driveway=spot.driveway,
    )
    return spot, hints, res.model, None, res.latency_ms


def save_photo(photo: bytes, subfolder: str = "checks") -> str:
    """Save under <upload_dir>/<subfolder>/<random hex>.jpg and return the path."""
    folder = Path(get_settings().upload_dir) / subfolder
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid.uuid4().hex}.jpg"
    path.write_bytes(photo)
    return str(path)


def photo_url(path: str | None) -> str | None:
    """'uploads/spots/ab12.jpg' -> '/uploads/spots/ab12.jpg' (served by FastAPI StaticFiles)."""
    if not path:
        return None
    rel = Path(path).relative_to(Path(get_settings().upload_dir)).as_posix()
    return f"/uploads/{rel}"


def run_check(engine: Engine, lat: float, lng: float, at: datetime | None = None, side: str | None = None,
              rpp_area: str | None = None, disabled_placard: bool = False, accuracy_m: float | None = None,
              photo: bytes | None = None, user_id: int | None = None) -> dict:
    t0 = time.perf_counter()
    now = to_sf(at) if at else now_sf()
    timings: dict[str, int] = {}

    spot = hints = vlm_model = vlm_error = photo_path = None
    if photo:
        photo_path = save_photo(photo)
        spot, hints, vlm_model, vlm_error, timings["vlm"] = analyze_photo(photo)

    t = time.perf_counter()
    ctx = lookup(engine, lat, lng, side_hint=side, on_date=now.date())
    facts = evaluate(ctx, now, vision=hints, opts=DriverOptions(rpp_area=rpp_area, disabled_placard=disabled_placard))
    timings["rules"] = int((time.perf_counter() - t) * 1000)

    if vlm_error:
        facts.warnings.append("Couldn't read your photo; this answer uses city data only")
    if accuracy_m and accuracy_m > GPS_POOR_M:
        facts.confidence = "low"
        facts.warnings.append(f"Your GPS is only accurate to about {int(accuracy_m)} m: the street match may be wrong")

    exp, exp_source, llm_model, timings["llm"], exp_error = explain(facts)
    timings["total"] = int((time.perf_counter() - t0) * 1000)

    with engine.begin() as c:
        check_id = c.execute(text("""
            INSERT INTO park_checks (user_id, lat, lng, checked_for, verdict, confidence, street, facts, explanation,
                                     explanation_source, llm_model, photo_path, vlm, vlm_model, timings_ms)
            VALUES (:uid, :lat, :lng, :at, :v, :c, :st, :facts, :exp, :src, :llm, :pp, :vlm, :vlm_model, :tm)"""), {
            "uid": user_id, "lat": lat, "lng": lng, "at": now.replace(tzinfo=None), "v": facts.verdict,
            "c": facts.confidence, "st": facts.street, "facts": facts.model_dump_json(), "exp": exp.model_dump_json(),
            "src": exp_source, "llm": llm_model, "pp": photo_path,
            "vlm": spot.model_dump_json() if spot else None, "vlm_model": vlm_model, "tm": json.dumps(timings),
        }).lastrowid

    from app.routers.park import DISCLAIMER, STREET_ONLY
    return {
        "check_id": check_id,
        "disclaimer": DISCLAIMER,
        "street_only": STREET_ONLY,
        "verdict": facts.verdict,
        "confidence": facts.confidence,
        "headline": exp.headline,
        "explanation": exp.explanation,
        "tips": exp.tips,
        "street": facts.street,
        "leave_by": facts.leave_by,
        "leave_by_text": facts.leave_by_text,
        "can_park_from_text": facts.can_park_from_text,
        "pay_required_now": facts.pay_required_now,
        "hourly_rate_text": facts.hourly_rate_text,
        "pay_until_text": facts.pay_until_text,
        "estimated_cost_text": facts.estimated_cost_text,
        "warnings": facts.warnings,
        "facts": facts.model_dump(),
        "photo": spot.model_dump() if spot else None,
        "explanation_source": exp_source,
        "explanation_error": exp_error,          # why the LLM answer was not used (None when it was)
        "photo_error": vlm_error,
        "timings_ms": timings,
    }
