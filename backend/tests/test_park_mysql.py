"""Feature 1 end to end on MySQL (parking_test DB): import -> lookup -> rules -> API.

Street sweeping rows are the real DataSF rows for Lombard St between Webster and Fillmore
(both sides). The meters and the regulation are test data placed on that block.
Nebius is faked, so this runs offline and gives the same answer every time.

    pytest -m mysql -v
"""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.app_schema import ensure_app_schema
from app.ingest import loader
from app.ingest.schema import SPECS
from app.main import app
from app.rules.calendar import SF_TZ
from app.rules.context import lookup
from app.database import get_engine
from app.services import explain as explain_mod
from app.services import nebius, park_check
from tests.test_ingest_mysql import engine  # noqa: F401  (reuses the parking_test engine fixture)

pytestmark = pytest.mark.mysql

# Real DataSF geometry (fetched Nov 26): each side of Lombard has its own line along its curb, ~14 m apart.
NORTH_LINE = {"type": "LineString", "coordinates": [[-122.43440469859, 37.800051548758], [-122.434534614715, 37.800098817722],
                                                    [-122.43594150371, 37.799920166422], [-122.43604617343, 37.799842952496]]}
SOUTH_LINE = {"type": "LineString", "coordinates": [[-122.43440469859, 37.800051548758], [-122.434509743819, 37.799974445042],
                                                    [-122.435916390261, 37.799795824701], [-122.43604617343, 37.799842952496]]}


def _sweep(cnn, side, lr, day, weeks, bid):
    line = NORTH_LINE if side == "North" else SOUTH_LINE
    w = dict(zip(["week1", "week2", "week3", "week4", "week5"], [str(x) for x in weeks]))
    return {"cnn": cnn, "corridor": "Lombard St", "limits": "Webster St  -  Fillmore St", "blockside": side,
            "cnnrightleft": lr, "weekday": day, "fullname": day, "fromhour": "6", "tohour": "8", "holidays": "0",
            "blocksweepid": bid, "line": line, **w}


LOMBARD = [
    _sweep("8459201", "North", "R", "Tues", (1, 0, 1, 0, 0), "1"),
    _sweep("8459201", "North", "R", "Tues", (0, 1, 0, 1, 0), "2"),
    _sweep("8459201", "North", "R", "Thu", (1, 0, 1, 0, 0), "3"),
    _sweep("8459101", "South", "L", "Mon", (1, 0, 1, 0, 0), "4"),
    _sweep("8459101", "South", "L", "Mon", (0, 1, 0, 1, 0), "5"),
    _sweep("8459101", "South", "L", "Wed", (1, 1, 1, 1, 1), "6"),
    _sweep("8459101", "South", "L", "Fri", (1, 0, 1, 0, 0), "7"),
    _sweep("8459101", "South", "L", "Fri", (0, 1, 0, 1, 0), "8"),
]
METERS = [
    {"post_id": "LOM-N1", "street_name": "LOMBARD ST", "street_num": "2101", "cap_color": "Grey",
     "active_meter_flag": "M", "meter_type": "SS", "on_offstreet_type": "ON", "jurisdiction": "SFMTA",
     "shape": {"type": "Point", "coordinates": [-122.43500, 37.80005]}},
    {"post_id": "LOM-S1", "street_name": "LOMBARD ST", "street_num": "2100", "cap_color": "Yellow",
     "active_meter_flag": "M", "meter_type": "SS", "on_offstreet_type": "ON", "jurisdiction": "SFMTA",
     "shape": {"type": "Point", "coordinates": [-122.43500, 37.79988]}},
]
POLICIES = [{"postid": pid, "dayofweek": d, "starttime": s, "endtime": e, "scheduletype": t, "hourlyrate": r,
             "timelimitminutes": lim, "startdate": "2026-11-10T00:00:00.000", "enddate": "2200-12-31T00:00:00.000"}
            for pid in ("LOM-N1", "LOM-S1") for d in ("Mo", "Tu", "We", "Th", "Fr", "Sa")
            for s, e, t, r, lim in (("0:00", "9:00", "FREE", None, None), ("9:00", "18:00", "OP", "3", "120"),
                                    ("18:00", "24:00", "FREE", None, None))]
REGS = [{"objectid": "900", "regulation": "Time limited", "days": "M-F", "hours": "900-1800", "hrs_begin": "900",
         "hrs_end": "1800", "hrlimit": "2", "rpparea1": "N",
         "shape": {"type": "MultiLineString", "coordinates": [[[-122.43440, 37.80014], [-122.43604, 37.79993]]]}}]

NORTH = dict(lat=37.80004, lng=-122.4352)
SOUTH = dict(lat=37.79986, lng=-122.4352)


@pytest.fixture(scope="module")
def loaded(engine):  # noqa: F811
    for key, rows in (("street_sweeping", LOMBARD), ("parking_meters", METERS),
                      ("meter_policies", POLICIES), ("parking_regs", REGS)):
        with engine.begin() as c:
            c.execute(text(f"DELETE FROM {SPECS[key].table}"))     # allow a smaller import than earlier tests
        res = loader.load_dataset(engine, key, [rows], source="test")
        assert res["status"] == "success", res
    ensure_app_schema(engine)
    return engine


@pytest.fixture
def client(loaded, monkeypatch):
    app.dependency_overrides[get_engine] = lambda: loaded

    def no_llm(*a, **k):
        raise nebius.NebiusError("offline test")
    monkeypatch.setattr(explain_mod.nebius, "llm_json", no_llm)
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_lookup_picks_the_right_side(loaded):
    """The exact point from the user's Nov 26 run: 2.8 m from the north curb line."""
    n = lookup(loaded, **NORTH)
    s = lookup(loaded, **SOUTH)
    assert n.per_side_lines and n.distance_to_street_m < 4
    assert n.side == "North" and n.side_confident
    assert {r.weekday_raw for r in n.sweeping} == {"Tues", "Thu"}
    assert s.side == "South" and {r.weekday_raw for r in s.sweeping} == {"Mon", "Wed", "Fri"}
    assert n.meter.post_id == "LOM-N1"            # the yellow meter across the street is ignored
    assert s.meter.post_id == "LOM-S1"
    assert [r.regulation for r in n.regulations] == ["Time limited"]


def test_api_sweeping_now_is_illegal(client):
    r = client.post("/park/check", json={**NORTH, "at": "2026-12-01T07:00:00"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["verdict"] == "illegal"
    assert body["headline"] == "No, you can't park here until 8:00 AM today."
    assert body["explanation_source"] == "template" and "offline test" in body["explanation_error"]
    assert body["street"] == "Lombard St (Webster St - Fillmore St), North side"
    assert body["confidence"] == "high" and body["warnings"] == []


def test_api_metered_afternoon(client):
    body = client.post("/park/check", json={**NORTH, "at": "2026-11-30T16:30:00"}).json()   # Mon
    assert body["verdict"] == "legal_with_limits"
    assert body["hourly_rate_text"] == "$3.00/hr" and body["pay_until_text"] == "6:00 PM today"
    assert body["leave_by_text"] == "6:00 AM tomorrow (Tue)"


def test_api_south_side_yellow_meter_is_commercial_only(client):
    body = client.post("/park/check", json={**SOUTH, "at": "2026-11-30T12:00:00"}).json()
    assert body["verdict"] == "illegal" and "commercial" in " ".join(body["facts"]["reasons"]).lower()


def test_api_thanksgiving_meters_off(client):
    body = client.post("/park/check", json={**NORTH, "at": "2026-11-26T12:00:00"}).json()
    assert not body["pay_required_now"] and "Thanksgiving" in body["facts"]["holiday_text"]


def test_api_rejects_points_outside_sf(client):
    assert client.post("/park/check", json={"lat": -122.4, "lng": 37.8}).status_code == 422


def test_api_photo_red_curb(client, monkeypatch):
    def fake_vlm(image, prompt, schema, **kw):
        return nebius.NebiusResult(data={
            "scene_description": "Red painted curb", "is_street_parking_photo": True, "empty_slots": 1,
            "slots": [{"position": "center", "curb_painted": True, "curb_color": "red", "confidence": 0.95}],
            "curb_stencil_text": [], "signs": [], "parking_meter_visible": False, "fire_hydrant_visible": True,
            "driveway_visible": False, "notes": ""}, model="fake-vlm", json_mode="json_schema", latency_ms=5, raw_text="")
    monkeypatch.setattr(park_check.nebius, "vlm_json", fake_vlm)
    r = client.post("/park/check-photo", data={**{k: str(v) for k, v in NORTH.items()}, "at": "2026-11-30T12:00:00"},
                    files={"photo": ("curb.jpg", b"\xff\xd8fakejpeg", "image/jpeg")})
    body = r.json()
    assert body["verdict"] == "illegal" and body["photo"]["slots"][0]["curb_color"] == "red"
    assert any("hydrant" in w.lower() for w in body["warnings"])


def test_llm_answer_that_contradicts_verdict_is_replaced(client, monkeypatch):
    def lying_llm(*a, **k):
        return nebius.NebiusResult(data={"headline": "Yes, park anywhere!", "explanation": "x", "tips": []},
                                   model="fake-llm", json_mode="json_schema", latency_ms=5, raw_text="")
    monkeypatch.setattr(explain_mod.nebius, "llm_json", lying_llm)
    body = client.post("/park/check", json={**NORTH, "at": "2026-12-01T07:00:00"}).json()
    assert body["verdict"] == "illegal" and body["headline"].startswith("No")
    assert body["explanation_source"] == "template_after_llm_disagreed"


def test_checks_are_logged(loaded):
    with loaded.connect() as c:
        n = c.execute(text("SELECT COUNT(*) FROM park_checks")).scalar()
    assert n >= 5


def test_rules_debug_endpoint(client):
    body = client.get("/park/rules", params=NORTH).json()
    assert body["side"] == "North" and body["raw"]["meter"]["post_id"] == "LOM-N1"
    kinds = {r["kind"] for r in body["rules"]}
    assert "sweeping" in kinds and "meter" in kinds
    assert any(r["text"].startswith("Tue 6:00 AM-8:00 AM, weeks 1, 2, 3, 4") for r in body["rules"])
    assert any("9:00 AM-6:00 PM" in r["text"] and "2 hour limit" in r["text"] for r in body["rules"])
