"""Train tab (admins only): an expert labels photos, the AI is scored against the labels and learns lessons.

How the model "learns" without changing Gemma's weights (we only call it through Nebius):
  1. Gold labels: the trainer answers the same detection questions the AI answers -> exact accuracy.
  2. Lessons: for a mistake the trainer writes one rule ("A sloped curb in front of a business is a
     drive-through, not a parking space") and ticks "Teach the AI". Active lessons are appended to the
     VLM prompt (prompts.spot_prompt), so every later analysis follows them (in-context learning).
  3. Re-test: re-run the AI with the current prompt + lessons on every labeled photo and compare the
     detection score with the score at labeling time -> shows whether the lessons helped.
  The labeled set is also the dataset for real fine-tuning later (export_jsonl).
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.config import get_settings
from app.services.prompts import SpotAnalysis

log = logging.getLogger(__name__)
PROMPT_VERSION = "v3"
MAX_LESSONS = 15

COLORS = ("red", "yellow", "white", "green", "blue", "grey", "unknown")
# The questions the trainer answers. Every scored one is also predicted by the AI (ai_labels).
QUESTIONS = [
    # key, label, type, scored
    ("is_street_parking_photo", "Is this a street parking photo?", "bool", True),
    ("photo_quality", "Photo quality", "choice:good,blurry,dark,curb_hidden", True),
    ("curb_main_color", "Main curb color nearest the camera", "color", True),
    ("curb_cut_or_driveway", "Driveway, drive-through, garage entrance or sloped curb (curb cut)?", "bool", True),
    ("gap_too_short", "Is there a gap between cars that is too short for a car?", "bool", True),
    ("empty_spaces", "How many empty spaces where a whole car can legally park?", "int", True),
    ("space_colors", "Curb color of each empty space", "colors", True),
    ("fire_hydrant", "Fire hydrant near the free curb?", "bool", True),
    ("bus_zone", "Bus stop or bus zone?", "bool", True),
    ("crosswalk_or_corner", "Crosswalk or street corner at the free curb?", "bool", True),
    ("bike_lane_or_obstruction", "Bike lane, parklet, bike rack or bulb-out in the parking lane?", "bool", True),
    ("parking_meter", "Parking meter visible?", "bool", True),
    ("construction_signs", "Construction or temporary no-parking signs?", "bool", True),
    ("no_parking_sign", "Does a no parking / no stopping / tow-away sign apply here?", "choice:yes,no,not_sure", True),
    ("stencil_text", "Words stenciled on the curb (as printed)", "text", False),
    ("signs_text", "Parking signs you can read (as printed)", "text", False),
]
SCORED = [q[0] for q in QUESTIONS if q[3]]
LABELS = {q[0]: q[1] for q in QUESTIONS}

# ------------------------------------------------------------------ lessons cache (used by analyze_photo)
_lessons: list[str] = []
_lock = threading.Lock()


def current_lessons() -> list[str]:
    return list(_lessons)


def refresh_lessons(engine: Engine) -> list[str]:
    global _lessons
    try:
        with engine.connect() as c:
            rows = c.execute(text("SELECT lesson FROM training_examples WHERE lesson_active = 1 AND lesson <> '' "
                                  "ORDER BY updated_at DESC LIMIT :n"), {"n": MAX_LESSONS}).scalars().all()
    except Exception as exc:  # noqa: BLE001 - table missing on a fresh DB: no lessons
        log.info("no lessons loaded: %s", exc)
        rows = []
    with _lock:
        _lessons = [r for r in rows if r]
    return list(_lessons)


# ------------------------------------------------------------------ AI answers to the same questions
def ai_labels(spot: SpotAnalysis) -> dict:
    kinds = {s.kind for s in spot.parking_signs()}
    gaps = spot.gaps or []
    main = spot.curb_main_color
    if main is None:                                      # v2 replies
        main = spot.slots[0].curb_color if spot.slots else "unknown"
    if main not in ("grey", "unknown") and spot.curb_main_painted is False:
        main = "grey"
    return {
        "is_street_parking_photo": spot.is_street_parking_photo,
        "photo_quality": spot.photo_quality,
        "curb_main_color": main,
        "curb_cut_or_driveway": spot.driveway,
        "gap_too_short": any(g.length_vs_car == "shorter_than_a_car" for g in gaps),
        "empty_spaces": len(spot.slots),
        "space_colors": [x.curb_color for x in spot.slots],
        "fire_hydrant": spot.fire_hydrant_visible,
        "bus_zone": spot.bus_zone_visible,
        "crosswalk_or_corner": spot.crosswalk_or_corner_visible,
        "bike_lane_or_obstruction": spot.bike_lane_or_obstruction_visible,
        "parking_meter": spot.parking_meter_visible,
        "construction_signs": spot.construction_or_temporary_signs_visible,
        "no_parking_sign": "yes" if kinds & {"no_parking", "no_stopping", "tow_away"} else "no",
        "stencil_text": ", ".join(spot.curb_stencil_text),
        "signs_text": "; ".join(s.text for s in spot.signs),
    }


def validate_labels(d: dict) -> dict:
    out = {}
    for key, label, typ, _ in QUESTIONS:
        v = d.get(key)
        if typ == "bool":
            if not isinstance(v, bool):
                raise HTTPException(422, f"Answer: {label}")
        elif typ == "int":
            if not isinstance(v, int) or not 0 <= v <= 10:
                raise HTTPException(422, f"Answer: {label} (0-10)")
        elif typ == "color":
            if v not in COLORS:
                raise HTTPException(422, f"Answer: {label}")
        elif typ == "colors":
            if not isinstance(v, list) or any(c not in COLORS for c in v):
                raise HTTPException(422, f"Answer: {label}")
        elif typ.startswith("choice:"):
            if v not in typ[7:].split(","):
                raise HTTPException(422, f"Answer: {label}")
        else:
            v = (v or "").strip()[:500]
        out[key] = v
    if len(out["space_colors"]) != out["empty_spaces"]:
        raise HTTPException(422, f"Give one curb color per empty space ({out['empty_spaces']} spaces)")
    return out


def score(ai: dict, gold: dict) -> dict:
    """Per question: did the AI give the trainer's answer? (signs: 'not_sure' from the trainer is skipped)"""
    out = {}
    for k in SCORED:
        if k == "no_parking_sign" and gold[k] == "not_sure":
            continue
        out[k] = ai.get(k) == gold.get(k)
    return out


# ------------------------------------------------------------------ examples
def _paths(photo_id: str) -> tuple[Path, Path]:
    if not photo_id or not all(ch in "0123456789abcdef" for ch in photo_id) or len(photo_id) != 32:
        raise HTTPException(422, "Invalid photo_id")
    folder = Path(get_settings().upload_dir) / "training"
    return folder / f"{photo_id}.jpg", folder / f"{photo_id}.json"


def analyze(photo: bytes) -> dict:
    """Step 1: save the photo, run the AI (with the current lessons), return its answers to the questions."""
    from app.services.park_check import analyze_photo, photo_url, save_photo
    path = save_photo(photo, "training")
    photo_id = Path(path).stem
    spot, _, model, err, ms = analyze_photo(photo)
    ai = ai_labels(spot) if spot else None
    meta = {"analysis": spot.model_dump() if spot else None, "ai": ai, "model": model, "error": err,
            "prompt_version": PROMPT_VERSION, "lessons": len(current_lessons()), "latency_ms": ms}
    Path(path).with_suffix(".json").write_text(json.dumps(meta))
    return {"photo_id": photo_id, "photo_url": photo_url(path), "ai": ai, "ai_error": err, "latency_ms": ms,
            "scene": spot.scene_description if spot else None, "paint_evidence": spot.paint_evidence if spot else None,
            "guardrails": spot.guardrails if spot else [], "questions": questions()}


def questions() -> list[dict]:
    return [{"key": k, "label": lbl, "type": t, "scored": sc} for k, lbl, t, sc in QUESTIONS]


def save_example(engine: Engine, trainer_id: int, photo_id: str, labels: dict, lesson: str | None, teach: bool,
                 lat: float | None = None, lng: float | None = None) -> dict:
    jpg, meta_path = _paths(photo_id)
    if not jpg.exists():
        raise HTTPException(404, "Photo not found: analyze it first")
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    gold = validate_labels(labels)
    ai = meta.get("ai")
    sc = score(ai, gold) if ai else {}
    lesson = (lesson or "").strip()[:400]
    now = datetime.now()
    with engine.begin() as c:
        eid = c.execute(text("""
            INSERT INTO training_examples (trainer_id, photo_path, lat, lng, prompt_version, model, analysis, ai, labels,
                                           scores, correct, total, lesson, lesson_active, created_at, updated_at)
            VALUES (:t, :p, :lat, :lng, :pv, :m, :an, :ai, :lb, :sc, :ok, :n, :ls, :la, :now, :now)"""), {
            "t": trainer_id, "p": str(jpg), "lat": lat, "lng": lng, "pv": meta.get("prompt_version", PROMPT_VERSION),
            "m": meta.get("model"), "an": json.dumps(meta.get("analysis")), "ai": json.dumps(ai), "lb": json.dumps(gold),
            "sc": json.dumps(sc), "ok": sum(sc.values()), "n": len(sc), "ls": lesson, "la": int(bool(teach and lesson)),
            "now": now}).lastrowid
    refresh_lessons(engine)
    return get_example(engine, eid)


def _row(r: dict) -> dict:
    from app.services.park_check import photo_url
    j = lambda v: json.loads(v) if isinstance(v, str) else v  # noqa: E731
    sc = j(r["scores"]) or {}
    return {"id": r["id"], "photo_url": photo_url(r["photo_path"]), "created_at": r["created_at"].isoformat(),
            "prompt_version": r["prompt_version"], "model": r["model"], "ai": j(r["ai"]), "labels": j(r["labels"]),
            "scores": sc, "correct": r["correct"], "total": r["total"],
            "score": round(r["correct"] / r["total"], 3) if r["total"] else None,
            "wrong": [LABELS[k] for k, ok in sc.items() if not ok],
            "lesson": r["lesson"], "lesson_active": bool(r["lesson_active"])}


COLS = ("id, photo_path, created_at, prompt_version, model, ai, labels, scores, correct, total, lesson, "
        "lesson_active")


def get_example(engine: Engine, eid: int) -> dict:
    with engine.connect() as c:
        r = c.execute(text(f"SELECT {COLS} FROM training_examples WHERE id = :id"), {"id": eid}).mappings().first()
    if not r:
        raise HTTPException(404, "Training example not found")
    return _row(dict(r))


def list_examples(engine: Engine, limit: int = 200) -> list[dict]:
    with engine.connect() as c:
        rows = c.execute(text(f"SELECT {COLS} FROM training_examples ORDER BY id DESC LIMIT :n"),
                         {"n": limit}).mappings().all()
    return [_row(dict(r)) for r in rows]


def update_lesson(engine: Engine, eid: int, lesson: str | None, active: bool | None) -> dict:
    sets, params = [], {"id": eid, "now": datetime.now()}
    if lesson is not None:
        sets.append("lesson = :ls")
        params["ls"] = lesson.strip()[:400]
    if active is not None:
        sets.append("lesson_active = :la")
        params["la"] = int(active)
    if sets:
        with engine.begin() as c:
            c.execute(text(f"UPDATE training_examples SET {', '.join(sets)}, updated_at = :now WHERE id = :id"), params)
    refresh_lessons(engine)
    return get_example(engine, eid)


def delete_example(engine: Engine, eid: int) -> None:
    with engine.begin() as c:
        c.execute(text("DELETE FROM training_examples WHERE id = :id"), {"id": eid})
    refresh_lessons(engine)


# ------------------------------------------------------------------ detection score
def summary(engine: Engine) -> dict:
    ex = list_examples(engine, 1000)
    per = {}
    for k in SCORED:
        vals = [e["scores"][k] for e in ex if k in (e["scores"] or {})]
        per[k] = {"label": LABELS[k], "correct": sum(vals), "total": len(vals),
                  "accuracy": round(sum(vals) / len(vals), 3) if vals else None}
    tot = sum(e["total"] for e in ex)
    with engine.connect() as c:
        runs = c.execute(text("SELECT id, status, started_at, finished_at, prompt_version, lessons, done, total, "
                              "score, baseline, per_question FROM training_eval_runs ORDER BY id DESC LIMIT 5")
                         ).mappings().all()
    return {
        "examples": len(ex),
        "detection_score": round(sum(e["correct"] for e in ex) / tot, 3) if tot else None,
        "per_question": per,
        "weakest": sorted([v | {"key": k} for k, v in per.items() if v["accuracy"] is not None],
                          key=lambda v: v["accuracy"])[:3],
        "lessons": current_lessons(),
        "runs": [{**dict(r), "started_at": r["started_at"].isoformat(),
                  "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
                  "per_question": json.loads(r["per_question"]) if isinstance(r["per_question"], str) else r["per_question"]}
                 for r in runs],
        "prompt_version": PROMPT_VERSION,
    }


# ------------------------------------------------------------------ re-test (background)
def start_evaluation(engine: Engine) -> dict:
    with engine.begin() as c:
        busy = c.execute(text("SELECT id FROM training_eval_runs WHERE status = 'running' "
                              "AND started_at > NOW() - INTERVAL 1 HOUR")).first()
        if busy:
            raise HTTPException(409, "A re-test is already running")
        n = c.execute(text("SELECT COUNT(*) FROM training_examples")).scalar()
        if not n:
            raise HTTPException(422, "Label some photos first")
        rid = c.execute(text("INSERT INTO training_eval_runs (status, started_at, prompt_version, lessons, done, total) "
                             "VALUES ('running', :now, :pv, :ls, 0, :n)"),
                        {"now": datetime.now(), "pv": PROMPT_VERSION, "ls": len(current_lessons()), "n": n}).lastrowid
    threading.Thread(target=_run_eval, args=(engine, rid), daemon=True).start()
    return {"run_id": rid, "total": n, "status": "running"}


def _run_eval(engine: Engine, rid: int) -> None:
    from app.services.park_check import analyze_photo
    try:
        with engine.connect() as c:
            rows = [dict(r) for r in c.execute(text("SELECT id, photo_path, labels, correct, total FROM training_examples"))
                    .mappings().all()]
        hits = {k: [] for k in SCORED}
        ok = tot = base_ok = base_tot = 0
        for i, r in enumerate(rows, 1):
            gold = json.loads(r["labels"]) if isinstance(r["labels"], str) else r["labels"]
            try:
                spot, *_ = analyze_photo(Path(r["photo_path"]).read_bytes())
            except OSError:
                spot = None
            if spot:
                sc = score(ai_labels(spot), gold)
                for k, v in sc.items():
                    hits[k].append(v)
                ok, tot = ok + sum(sc.values()), tot + len(sc)
                base_ok, base_tot = base_ok + r["correct"], base_tot + r["total"]
            with engine.begin() as c:
                c.execute(text("UPDATE training_eval_runs SET done = :d WHERE id = :id"), {"d": i, "id": rid})
        per = {k: round(sum(v) / len(v), 3) if v else None for k, v in hits.items()}
        with engine.begin() as c:
            c.execute(text("UPDATE training_eval_runs SET status = 'done', finished_at = :now, score = :s, baseline = :b, "
                           "per_question = :pq WHERE id = :id"),
                      {"now": datetime.now(), "s": round(ok / tot, 3) if tot else None,
                       "b": round(base_ok / base_tot, 3) if base_tot else None, "pq": json.dumps(per), "id": rid})
    except Exception as exc:  # noqa: BLE001
        log.exception("re-test failed")
        with engine.begin() as c:
            c.execute(text("UPDATE training_eval_runs SET status = 'failed', finished_at = :now, per_question = :e "
                           "WHERE id = :id"), {"now": datetime.now(), "e": json.dumps({"error": str(exc)[:200]}), "id": rid})


def export_jsonl(engine: Engine, path: Path) -> int:
    ex = list_examples(engine, 100000)
    with path.open("w") as f:
        for e in ex:
            f.write(json.dumps({"image": e["photo_url"], "labels": e["labels"], "ai": e["ai"],
                                "lesson": e["lesson"]}) + "\n")
    return len(ex)
