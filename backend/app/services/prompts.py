"""Prompts + JSON schemas for Nebius, with Pydantic models to validate replies.

Kept in one file so the report can quote them and you can tune them in one place.

v2 (Nov 23, after testing gemma-3-27b-it on real photos):
- test2: model called an UNPAINTED curb "green" and invented a "NO STOPPING ANYTIME" sign
  (the real sign was a no-left-turn traffic sign).
- Fixes: describe the scene first, say whether the curb is painted at all, classify each sign,
  read curb stencils; code then forces grey for unpainted curbs and drops non-parking signs.

v3 (Nov 30, real-street test on Lombard St):
- a drive-through / sloped curb was counted as a parking slot
- a gap between two parked cars that was shorter than a car was counted as a slot
- a photo with no free curb at all still returned 1 slot
- a faded yellow curb with a "TOW AWAY" stencil was called unpainted
- Fixes: the model describes each GAP (length compared to a car, what blocks it, curb paint + the
  evidence it sees); CODE decides which gaps are slots (>= one car, nothing blocking). Curb paint
  must be judged on the curb top/face and stencils count as paint evidence. Expert lessons from the
  Train tab are appended to the prompt (see app/services/training.py).
- Meters: when the model sees a parking meter, the backend finds the city meters on the same side of
  the same block from the photo's GPS position (DataSF meter table, app/services/meters.py).
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

CurbColor = Literal["red", "yellow", "white", "green", "blue", "grey", "unknown"]
SignKind = Literal["street_sweeping", "no_parking", "no_stopping", "tow_away", "time_limit", "meter",
                   "permit_rpp", "loading", "disabled", "turn_restriction", "other_traffic", "unreadable"]
PARKING_SIGN_KINDS = {"street_sweeping", "no_parking", "no_stopping", "tow_away", "time_limit", "meter",
                      "permit_rpp", "loading", "disabled"}

# ------------------------------------------------------------------ VLM: spot photo
SPOT_PROMPT = """You analyze a street photo taken by a driver in San Francisco who wants to park.
Work in this order and be literal. Report only what is clearly visible; never guess.
A parking space must be long enough for a whole car (about 6 m / 20 ft, the length of the parked
cars next to it) along a curb where parking is allowed.

1. scene_description: 1-2 sentences about the curb nearest the camera: plain concrete or painted,
   which cars are parked along it, and where there is free curb.
2. photo_quality: good, blurry, dark, or curb_hidden (the curb nearest the camera can't be seen).
3. curb_main_painted / curb_main_color: the paint on the curb nearest the camera. Look at the TOP and
   the FACE of the curb only (not the sidewalk, road, cars, signs or spray marks on the sidewalk).
   Faded or partly worn paint still counts as painted: a dull yellow/ochre or beige-yellow strip
   along the curb is YELLOW; a white strip is WHITE; reddish is RED. Words stenciled on the curb
   (e.g. "TOW AWAY", "LOADING", "NO PARKING", "10 MIN") mean the curb IS painted.
   paint_evidence: what you see that decided the color, in a few words.
4. curb_cut_or_driveway: true if the curb dips or slopes down to road level for a driveway, garage,
   drive-through, parking-lot entrance or curb ramp, or there is a wide concrete apron in the
   parking lane. Cars may not park across it.
5. gaps: every stretch of EMPTY curb (no car parked) along the curb nearest the camera, left to right.
   For each gap:
   - position: left, center or right
   - length_vs_car: shorter_than_a_car (a bumper-to-bumper gap, even 2-4 m, is NOT enough),
     about_one_car, or two_or_more_cars. Compare with the length of the parked cars in the photo.
   - blocked_by: none, driveway, fire_hydrant, crosswalk_or_corner, bus_zone, bike_lane, red_curb,
     construction, or other. Use none only if a car could legally pull in there.
   - curb_painted, curb_color (red, yellow, white, green, blue; grey = plain concrete; unknown =
     hidden) and confidence 0.0-1.0 for this gap's curb.
   If no free curb is visible (all curb occupied, or the curb is not in view), gaps is [].
6. curb_stencil_text: words stenciled on the curb, only if readable.
7. signs: every sign you can read. Copy the text exactly as printed. Set kind:
   street_sweeping, no_parking, no_stopping, tow_away, time_limit, meter, permit_rpp, loading,
   disabled; or turn_restriction / other_traffic for traffic signs that are NOT about parking
   (no left turn, one way, speed limit); or unreadable. Never write text you cannot read.
8. parking_meter_visible, fire_hydrant_visible, bus_zone_visible, crosswalk_or_corner_visible,
   bike_lane_or_obstruction_visible (bike lane, parklet, bike rack or bulb-out in the parking lane),
   construction_or_temporary_signs_visible: true only if clearly visible.
9. If the photo is not a street parking scene, is_street_parking_photo is false."""

GAP_LENGTHS = ["shorter_than_a_car", "about_one_car", "two_or_more_cars"]
GAP_BLOCKERS = ["none", "driveway", "fire_hydrant", "crosswalk_or_corner", "bus_zone", "bike_lane", "red_curb",
                "construction", "other"]
COLORS = ["red", "yellow", "white", "green", "blue", "grey", "unknown"]
_B = {"type": "boolean"}

SPOT_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "scene_description": {"type": "string"},
        "is_street_parking_photo": _B,
        "photo_quality": {"type": "string", "enum": ["good", "blurry", "dark", "curb_hidden"]},
        "curb_main_painted": _B,
        "curb_main_color": {"type": "string", "enum": COLORS},
        "paint_evidence": {"type": "string"},
        "curb_cut_or_driveway": _B,
        "gaps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "position": {"type": "string", "enum": ["left", "center", "right"]},
                    "length_vs_car": {"type": "string", "enum": GAP_LENGTHS},
                    "blocked_by": {"type": "string", "enum": GAP_BLOCKERS},
                    "curb_painted": _B,
                    "curb_color": {"type": "string", "enum": COLORS},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
                "required": ["position", "length_vs_car", "blocked_by", "curb_painted", "curb_color", "confidence"],
                "additionalProperties": False,
            },
        },
        "curb_stencil_text": {"type": "array", "items": {"type": "string"}},
        "signs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "kind": {"type": "string", "enum": sorted(SignKind.__args__)},
                },
                "required": ["text", "kind"],
                "additionalProperties": False,
            },
        },
        "parking_meter_visible": _B,
        "fire_hydrant_visible": _B,
        "bus_zone_visible": _B,
        "crosswalk_or_corner_visible": _B,
        "bike_lane_or_obstruction_visible": _B,
        "construction_or_temporary_signs_visible": _B,
        "notes": {"type": "string"},
    },
    "required": ["scene_description", "is_street_parking_photo", "photo_quality", "curb_main_painted",
                 "curb_main_color", "paint_evidence", "curb_cut_or_driveway", "gaps", "curb_stencil_text", "signs",
                 "parking_meter_visible", "fire_hydrant_visible", "bus_zone_visible", "crosswalk_or_corner_visible",
                 "bike_lane_or_obstruction_visible", "construction_or_temporary_signs_visible", "notes"],
    "additionalProperties": False,
}

PAINT_WORDS = ("TOW AWAY", "TOW-AWAY", "LOADING", "NO PARKING", "NO STOPPING", "PASSENGER", "MIN")


def spot_prompt(lessons: list[str] | None = None) -> str:
    """SPOT_PROMPT + rules taught by the model trainer in the Train tab (newest first, max 15)."""
    if not lessons:
        return SPOT_PROMPT
    rules = "\n".join(f"- {x.strip()}" for x in lessons[:15] if x.strip())
    return SPOT_PROMPT + "\n\nLessons from expert reviewers of earlier photos (follow them):\n" + rules


class Slot(BaseModel):
    position: Literal["left", "center", "right"] = "center"
    curb_painted: bool = False
    curb_color: CurbColor = "unknown"
    confidence: float = Field(0.0, ge=0, le=1)


class Gap(Slot):
    length_vs_car: Literal["shorter_than_a_car", "about_one_car", "two_or_more_cars"] = "about_one_car"
    blocked_by: str = "none"


class Sign(BaseModel):
    text: str
    kind: SignKind = "unreadable"


class SpotAnalysis(BaseModel):
    scene_description: str = ""
    is_street_parking_photo: bool
    empty_slots: int = Field(0, ge=0)          # v2 replies; v3 is computed from gaps in normalized()
    slots: list[Slot] = []                     # usable spaces (v3: derived from gaps)
    photo_quality: str = "good"
    curb_main_painted: bool | None = None
    curb_main_color: CurbColor | None = None
    paint_evidence: str = ""
    curb_cut_or_driveway: bool = False
    gaps: list[Gap] | None = None
    bus_zone_visible: bool = False
    crosswalk_or_corner_visible: bool = False
    bike_lane_or_obstruction_visible: bool = False
    construction_or_temporary_signs_visible: bool = False
    guardrails: list[str] = []                 # what code changed, for the report / trainer
    curb_stencil_text: list[str] = []
    signs: list[Sign] = []
    parking_meter_visible: bool = False
    fire_hydrant_visible: bool = False
    driveway_visible: bool = False
    notes: str = ""

    def normalized(self) -> "SpotAnalysis":
        """Apply code-side guardrails to whatever the model said."""
        notes: list[str] = []
        stencil = " ".join(self.curb_stencil_text).upper()
        stencil_paint = any(w in stencil for w in PAINT_WORDS)

        def fix(x: Slot) -> Slot:
            if not x.curb_painted and x.curb_color not in ("grey", "unknown"):
                # model contradicted itself: unpainted curb cannot be green/red/...
                notes.append(f"unpainted curb called {x.curb_color}: set to grey")
                x = x.model_copy(update={"curb_color": "grey", "confidence": min(x.confidence, 0.5)})
            if x.curb_color == "grey" and (stencil_paint or self.curb_main_painted):
                # "TOW AWAY" stencils / a painted main curb contradict "plain concrete": make the user choose
                notes.append("stencil or painted curb but gap called unpainted: set to unknown")
                x = x.model_copy(update={"curb_color": "unknown", "confidence": min(x.confidence, 0.4)})
            return x

        if self.gaps is not None:                                   # v3: code decides what is a space
            slots: list[Slot] = []
            for g in self.gaps:
                if g.length_vs_car == "shorter_than_a_car":
                    notes.append(f"{g.position} gap shorter than a car: not a space")
                    continue
                if g.blocked_by != "none":
                    notes.append(f"{g.position} gap blocked by {g.blocked_by}: not a space")
                    continue
                if g.curb_painted and g.curb_color == "red":
                    notes.append(f"{g.position} gap has a red curb: not a space")
                    continue
                n = 2 if g.length_vs_car == "two_or_more_cars" else 1
                slots += [fix(Slot(position=g.position, curb_painted=g.curb_painted, curb_color=g.curb_color,
                                   confidence=g.confidence))] * n
            if self.photo_quality == "curb_hidden" and slots:
                notes.append("curb hidden: no spaces counted")
                slots = []
            if not self.is_street_parking_photo and slots:
                notes.append("not a street parking photo: no spaces counted")
                slots = []
            return self.model_copy(update={"slots": slots, "empty_slots": len(slots),
                                           "guardrails": list(dict.fromkeys(notes))})

        slots = [fix(x) for x in self.slots]                        # v2 replies
        return self.model_copy(update={
            "slots": slots,
            "empty_slots": len(slots) if slots else self.empty_slots,
            "guardrails": list(dict.fromkeys(notes)),
        })

    @property
    def driveway(self) -> bool:
        return self.curb_cut_or_driveway or self.driveway_visible

    def parking_signs(self) -> list[Sign]:
        """Only signs that matter for parking (drops turn restrictions, other traffic, unreadable)."""
        return [s for s in self.signs if s.kind in PARKING_SIGN_KINDS]


# ------------------------------------------------------------------ LLM: explain verdict
EXPLAIN_SYSTEM = """You are Parking AI, a San Francisco parking assistant.
You receive FACTS computed by a rules engine from official city data.
Write a short, friendly answer for a driver standing at the curb.
Hard rules:
- Use ONLY the facts given. Never invent rules, prices, times or street names.
- NEVER change the verdict. If verdict is "illegal", do not suggest it is fine.
- Copy times exactly as written in the *_text fields (e.g. "6:00 AM tomorrow (Wed)").
  Never write ISO timestamps and never compute new times.
- Only state a reason for a time if that reason is in the facts. Do not connect facts
  that the facts do not connect.
- headline: one sentence, max 15 words, starts with Yes, No, or Not sure.
- explanation: 1-3 short sentences with the reasons.
- tips: 0-3 short practical tips drawn only from the facts."""

EXPLAIN_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "explanation": {"type": "string"},
        "tips": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["headline", "explanation", "tips"],
    "additionalProperties": False,
}


class Explanation(BaseModel):
    headline: str
    explanation: str
    tips: list[str] = []


# ------------------------------------------------------------------ LLM: recommend a place to park
RECOMMEND_SYSTEM = """You are Parking AI, a San Francisco parking assistant.
A driver wants to park for STAY_MINUTES minutes. You get up to 5 OPTIONS near them, already checked
by a rules engine. Pick the single best option for this driver.
Consider, in this order:
1. fits_stay: options where the driver can stay the whole time beat options that end too early.
2. Total cost for the stay (est_cost_usd; street spots may be free or metered).
3. Walking distance (distance_m).
4. For street spots, freshness (age_min): an older report is more likely to be taken already.
Rules: choose only from the option ids given. Use only the data given; never invent prices, times or places.
reason: one short sentence a driver understands, naming the deciding factors with their numbers."""


def recommend_schema(option_ids: list[str]) -> dict:
    """The enum makes it impossible for the model to pick an option that doesn't exist."""
    return {
        "type": "object",
        "properties": {
            "choice": {"type": "string", "enum": option_ids},
            "reason": {"type": "string"},
        },
        "required": ["choice", "reason"],
        "additionalProperties": False,
    }
