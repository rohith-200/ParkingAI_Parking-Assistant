"""Prompt v3 guardrails, built from the 4 failures of the Nov 30 street test (code decides what a space is)."""
from app.services.prompts import SPOT_SCHEMA, SpotAnalysis, spot_prompt
from app.services.street import ai_details
from app.services.training import ai_labels, score, validate_labels

BASE = {"scene_description": "", "is_street_parking_photo": True, "photo_quality": "good", "curb_main_painted": False,
        "curb_main_color": "grey", "paint_evidence": "", "curb_cut_or_driveway": False, "gaps": [],
        "curb_stencil_text": [], "signs": [], "parking_meter_visible": False, "fire_hydrant_visible": False,
        "bus_zone_visible": False, "crosswalk_or_corner_visible": False, "bike_lane_or_obstruction_visible": False,
        "construction_or_temporary_signs_visible": False, "notes": ""}


def gap(length="about_one_car", blocked="none", color="grey", painted=False):
    return {"position": "center", "length_vs_car": length, "blocked_by": blocked, "curb_painted": painted,
            "curb_color": color, "confidence": 0.9}


def spot(**kw):
    return SpotAnalysis.model_validate({**BASE, **kw}).normalized()


def test_schema_requires_gap_reasoning():
    assert {"gaps", "curb_cut_or_driveway", "paint_evidence"} <= set(SPOT_SCHEMA["required"])


def test_drive_through_is_not_a_space():                       # photo 1
    s = spot(curb_cut_or_driveway=True, gaps=[gap(blocked="driveway")])
    assert s.empty_slots == 0 and s.driveway and ai_details(s)["driveway"] is True


def test_short_gap_between_cars_is_not_a_space():              # photo 2
    s = spot(gaps=[gap(length="shorter_than_a_car")])
    assert s.empty_slots == 0 and any("shorter than a car" in g for g in s.guardrails)


def test_no_free_curb_means_zero():                            # photo 3
    assert spot(gaps=[]).empty_slots == 0
    assert spot(photo_quality="curb_hidden", gaps=[gap()]).empty_slots == 0


def test_tow_away_stencil_overrides_unpainted():               # photo 4: faded yellow + "TOW AWAY"
    s = spot(curb_stencil_text=["TOW AWAY"], gaps=[gap(color="grey")])
    assert [x.curb_color for x in s.slots] == ["unknown"]       # the user / trainer must pick the color


def test_two_car_gap_and_colors():
    s = spot(gaps=[gap(length="two_or_more_cars"), gap(color="blue", painted=True), gap(color="red", painted=True)])
    assert [x.curb_color for x in s.slots] == ["grey", "grey", "blue"]     # red gap dropped


def test_lessons_go_into_prompt():
    p = spot_prompt(["A sloped curb in front of a business is a drive-through"])
    assert p.endswith("- A sloped curb in front of a business is a drive-through") and "expert reviewers" in p
    assert spot_prompt([]) == spot_prompt(None)


def test_trainer_score():
    s = spot(gaps=[gap()], parking_meter_visible=True)
    ai = ai_labels(s)
    gold = validate_labels({**ai, "empty_spaces": 0, "space_colors": [], "no_parking_sign": "not_sure"})
    sc = score(ai, gold)
    assert sc["empty_spaces"] is False and sc["space_colors"] is False and sc["parking_meter"] is True
    assert "no_parking_sign" not in sc                          # trainer unsure -> not scored
