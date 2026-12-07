"""v2 end to end on MySQL (parking_test): seller application -> admin approval -> search -> book ->
change / cancel rules -> seller console + earnings; street spot upload (manual and AI); profile; payments.

Uses the real Lombard St sweeping rows loaded by test_park_mysql. Nebius is faked. Dates are computed
from today, so this keeps passing on any day.

    pytest -m mysql -v
"""
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.app_schema import ensure_app_schema
from app.config import get_settings
from app.database import get_engine
from app.main import app
from app.rules.calendar import holiday
from app.services import nebius
from tests.test_ingest_mysql import engine  # noqa: F401
from tests.test_park_mysql import NORTH, SOUTH, loaded  # noqa: F401

pytestmark = pytest.mark.mysql
JPG = b"\xff\xd8\xff\xe0fakejpeg"


def _next_monday() -> date:
    d = date.today() + timedelta(days=2)
    while d.weekday() != 0 or holiday(d) or holiday(d + timedelta(days=1)):
        d += timedelta(days=1)
    return d


MON = _next_monday()
TUE = MON + timedelta(days=1)


def T(d: date, h: int, m: int = 0) -> str:
    return datetime(d.year, d.month, d.day, h, m).isoformat()


GARAGE = dict(lat=37.79990, lng=-122.43380)       # ~100 m from the Lombard test point


@pytest.fixture(scope="module")
def db(loaded):  # noqa: F811
    with loaded.begin() as c:
        for t in ("training_examples", "training_eval_runs", "bookings", "parking_slot_photos", "parking_slots", "seller_applications", "payment_methods",
                  "spot_feedback", "users"):
            c.execute(text(f"DROP TABLE IF EXISTS {t}"))
        # leftovers of the v1 schema, to prove the migration cleans them up
        c.execute(text("CREATE TABLE street_spots (id INT PRIMARY KEY)"))
        c.execute(text("CREATE TABLE bookings (id INT PRIMARY KEY, listing_id INT)"))
        c.execute(text("""CREATE TABLE users (id BIGINT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(100) NOT NULL,
                          email VARCHAR(255) NOT NULL, password_hash VARCHAR(100) NOT NULL,
                          role ENUM('driver','seller') NOT NULL DEFAULT 'driver',
                          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE KEY uq_email (email))"""))
    ensure_app_schema(loaded)
    return loaded


@pytest.fixture(scope="module")
def client(db):
    app.dependency_overrides[get_engine] = lambda: db
    s = get_settings()
    old = s.admin_emails
    s.admin_emails = "admin@test.com"
    yield TestClient(app)
    s.admin_emails = old
    app.dependency_overrides.clear()


def reg(client, name):
    r = client.post("/auth/register", json={"name": name, "email": f"{name}@test.com", "password": "secret123"})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture(scope="module")
def u(client):
    return {k: reg(client, k) for k in ("admin", "sam", "dana", "dev")}


def test_migration_from_v1(db):
    with db.connect() as c:
        tables = {r[0] for r in c.execute(text("SHOW TABLES"))}
        bcols = {r[0] for r in c.execute(text("SHOW COLUMNS FROM bookings"))}
        ucols = {r[0] for r in c.execute(text("SHOW COLUMNS FROM users"))}
    assert "street_spots" not in tables and "slot_id" in bcols and "license_plate" in ucols


# ------------------------------------------------------------------ seller application + admin review
APP_FORM = {"contact_name": "Sam Lee", "phone": "415-555-0100", "email": "sam@test.com", "business_name": "Marina Inn",
            "business_type": "motel", "address": "2055 Lombard St", "lat": str(GARAGE["lat"]),
            "lng": str(GARAGE["lng"]), "total_slots": "1", "description": "Covered lot behind the motel",
            "rules_text": "Enter from the alley. Show your code at the front desk.", "is_24h": "false",
            "open_time": "07:00", "close_time": "22:00", "open_days": "0,1,2,3,4,5",
            "price_per_hour": "4.00", "price_per_day": "30.00", "agreed": "true"}


def photos(n=2):
    return [("photos", (f"p{i}.jpg", JPG, "image/jpeg")) for i in range(n)]


@pytest.fixture(scope="module")
def place(client, u):
    assert client.get("/seller/status", headers=u["sam"]).json()["status"] == "none"
    assert client.get("/seller/place", headers=u["sam"]).status_code == 403          # locked
    assert client.post("/seller/applications", headers=u["sam"], data=APP_FORM).status_code == 422   # no photos
    assert client.post("/seller/applications", headers=u["sam"], data={**APP_FORM, "agreed": "false"},
                       files=photos()).status_code == 422
    r = client.post("/seller/applications", headers=u["sam"], data=APP_FORM, files=photos())
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "pending" and len(r.json()["application"]["photos"]) == 2
    assert client.post("/seller/applications", headers=u["sam"], data=APP_FORM, files=photos()).status_code == 409

    # admin review
    assert client.get("/admin/applications", headers=u["dana"]).status_code == 403
    apps = client.get("/admin/applications", headers=u["admin"]).json()
    aid = apps[0]["id"]
    assert client.post(f"/admin/applications/{aid}/reject", headers=u["admin"], json={}).status_code == 422
    client.post(f"/admin/applications/{aid}/reject", headers=u["admin"], json={"note": "Add a photo of the entrance"})
    st = client.get("/seller/status", headers=u["sam"]).json()
    assert st["status"] == "rejected" and "entrance" in st["message"]
    r = client.put("/seller/applications/current", headers=u["sam"], data=APP_FORM, files=photos(3))
    assert r.json()["status"] == "pending" and len(r.json()["application"]["photos"]) == 3
    ok = client.post(f"/admin/applications/{aid}/approve", headers=u["admin"], json={}).json()
    st = client.get("/seller/status", headers=u["sam"]).json()
    assert st["status"] == "approved" and st["place"]["id"] == ok["slot_id"]
    p = client.get("/seller/place", headers=u["sam"]).json()
    assert p["type"] == "private_parking" and p["business_type"] == "motel" and len(p["photos"]) == 3
    assert p["price_text"] == "$4.00/hr / $30.00/day" and p["hours_text"] == "7:00 AM-10:00 PM, Mon-Sat"
    return p


def test_seller_edits_place(client, u, place):
    r = client.patch("/seller/place", headers=u["sam"], json={"rules_text": "Use slot 1.", "price_per_day": "25.00"})
    assert r.json()["rules_text"] == "Use slot 1." and r.json()["price_per_day"] == 25.0
    assert client.patch("/seller/place", headers=u["sam"], json={"price_per_day": "2.00"}).status_code == 422
    assert client.patch("/seller/place", headers=u["dana"], json={"name": "x"}).status_code == 403
    client.patch("/seller/place", headers=u["sam"], json={"price_per_day": "30.00"})
    pid = place["photos"][0]["id"]
    assert len(client.delete(f"/seller/place/photos/{pid}", headers=u["sam"]).json()["photos"]) == 2


# ------------------------------------------------------------------ search + book + change rules
def test_search_later_and_quote(client, place):
    r = client.get("/parking/search", params={**NORTH, "start": T(TUE, 10), "end": T(TUE, 12)}).json()
    assert r["mode"] == "later" and r["street_note"]
    item = next(i for i in r["items"] if i["id"] == place["id"])
    assert item["kind"] == "private" and item["quote"]["total_text"] == "$8.00" and item["free_slots"] == 1
    closed = client.get("/parking/search", params={**NORTH, "start": T(TUE, 21), "end": T(TUE, 23)}).json()
    assert place["id"] not in [i["id"] for i in closed["items"]]
    q = client.get(f"/parking-slots/{place['id']}/quote", params={"start": T(TUE, 9), "end": T(TUE, 21)}).json()
    assert q["available"] and q["quote"]["total_text"] == "$30.00"       # 12 h capped at the daily rate


def test_booking_lifecycle(client, u, place):
    sid = place["id"]
    client.patch("/users/me", headers=u["dana"], json={"vehicle_make": "Toyota", "vehicle_model": "Camry",
                                                        "license_plate": "8abc123"})
    client.post("/users/me/payment-methods", headers=u["dana"], json={"brand": "visa", "last4": "4242"})
    now = T(MON, 12)
    b1 = client.post("/bookings", headers=u["dana"], json={"slot_id": sid, "start_time": T(TUE, 10),
                                                            "end_time": T(TUE, 12), "at": now})
    assert b1.status_code == 201, b1.text
    b1 = b1.json()
    assert b1["total_text"] == "$8.00" and b1["phase"] == "upcoming" and b1["can_cancel"]
    assert b1["vehicle"]["license_plate"] == "8ABC123" and b1["payment_label"] == "Visa ending 4242"

    # only 1 slot: overlapping booking refused, back-to-back allowed
    assert client.post("/bookings", headers=u["dev"], json={"slot_id": sid, "start_time": T(TUE, 11),
                                                            "end_time": T(TUE, 13), "at": now}).status_code == 409
    b2 = client.post("/bookings", headers=u["dev"], json={"slot_id": sid, "start_time": T(TUE, 12),
                                                          "end_time": T(TUE, 13), "at": now}).json()
    assert client.post("/bookings", headers=u["sam"], json={"slot_id": sid, "start_time": T(TUE, 14),
                                                            "end_time": T(TUE, 15), "at": now}).status_code == 403

    # upcoming: change times (overlap with b2 refused)
    r = client.patch(f"/bookings/{b1['id']}", headers=u["dana"], json={"start_time": T(TUE, 9), "end_time": T(TUE, 11), "at": now})
    assert r.json()["total_text"] == "$8.00" and r.json()["start_time"] == T(TUE, 9)
    assert client.patch(f"/bookings/{b1['id']}", headers=u["dana"],
                        json={"end_time": T(TUE, 12, 30), "at": now}).status_code == 409

    # current: cancel disabled, start locked, end can move
    during = T(TUE, 9, 30)
    cur = client.get(f"/bookings/{b1['id']}", headers=u["dana"]).json()
    assert cur["phase"] == "upcoming"      # real clock: still upcoming
    assert client.post(f"/bookings/{b1['id']}/cancel", headers=u["dana"], json={"at": during}).status_code == 409
    assert client.patch(f"/bookings/{b1['id']}", headers=u["dana"],
                        json={"start_time": T(TUE, 9, 30), "at": during}).status_code == 409
    ext = client.patch(f"/bookings/{b1['id']}", headers=u["dana"], json={"end_time": T(TUE, 11, 30), "at": during}).json()
    assert ext["phase"] == "current" and ext["can_cancel"] is False and ext["cancel_disabled_reason"]
    assert ext["total_text"] == "$10.00"
    assert client.patch(f"/bookings/{b1['id']}", headers=u["dana"],
                        json={"end_time": T(TUE, 13), "at": T(TUE, 14)}).status_code == 409        # past

    # cancel upcoming b2 (by the driver), twice -> 409; seller arrival window
    assert client.post(f"/bookings/{b2['id']}/cancel", headers=u["dev"], json={"at": now}).json()["status"] == "cancelled"
    assert client.post(f"/bookings/{b2['id']}/cancel", headers=u["dev"], json={"at": now}).status_code == 409
    assert client.post(f"/seller/bookings/{b1['id']}/arrived", headers=u["sam"], json={"at": now}).status_code == 409
    assert client.post(f"/seller/bookings/{b1['id']}/arrived", headers=u["sam"],
                       json={"at": T(TUE, 8, 45)}).json()["arrived"] is True

    mine = client.get("/bookings", headers=u["dana"]).json()
    assert [b["id"] for b in mine["upcoming"]] == [b1["id"]]
    seller = client.get("/seller/bookings", headers=u["sam"]).json()
    assert {b["driver_name"] for b in seller["upcoming"] + seller["past"]} == {"dana", "dev"}


def test_earnings(client, u, place, db):
    from app.security import CurrentUser
    from app.services import sellers
    sam = CurrentUser(id=client.get("/users/me", headers=u["sam"]).json()["id"], name="sam", email="sam@test.com",
                      role="driver")
    e = sellers.earnings(db, sam, "day", at=datetime.fromisoformat(T(TUE, 18)))
    assert e["all_time_text"] == "$10.00" and e["today_text"] == "$10.00"
    assert e["series"][-1]["amount"] == 10.0 and len(e["series"]) == 30
    m = sellers.earnings(db, sam, "month", at=datetime.fromisoformat(T(TUE, 18)))
    assert len(m["series"]) == 12 and m["series"][-1]["amount"] == 10.0


# ------------------------------------------------------------------ street spots (tab 3) + search now
def fake_vlm(color="green", n=2, painted=True, signs=()):
    def _f(image, prompt, schema, **kw):
        return nebius.NebiusResult(data={
            "scene_description": "test", "is_street_parking_photo": True, "empty_slots": n,
            "slots": [{"position": "center", "curb_painted": painted, "curb_color": color, "confidence": 0.95}] * n,
            "curb_stencil_text": [], "signs": list(signs), "parking_meter_visible": True,
            "fire_hydrant_visible": False, "driveway_visible": False, "notes": ""},
            model="fake", json_mode="json_schema", latency_ms=1, raw_text="")
    return _f


def upload(client, headers, analyze, at):
    return client.post("/parking-slots/street/photo", headers=headers,
                       data={**{k: str(v) for k, v in NORTH.items()}, "analyze": str(analyze).lower(), "at": at},
                       files={"photo": ("s.jpg", JPG, "image/jpeg")})


ANSWERS = {"cars_fit": 1, "curb_color": "grey", "meter_seen": True, "no_parking_zone": "no", "driveway": False}


def test_street_manual_then_window_and_feedback(client, u):
    now = T(MON, 12)
    up = upload(client, u["dana"], False, now).json()
    assert up["ai"] is None and up["photo_url"].startswith("/uploads/street/")
    s = client.post("/parking-slots/street", headers=u["dana"], json={"photo_id": up["photo_id"], **NORTH, **ANSWERS, "at": now})
    assert s.status_code == 201, s.text
    s = s.json()
    assert s["type"] == "street_parking_slot" and s["details_source"] == "user" and s["visible_minutes"] == 20
    assert s["name"].startswith("Lombard St")

    def ids(at):
        return [i["id"] for i in client.get("/parking/search", params={**NORTH, "at": at, "types": "street"}).json()["items"]]
    found = client.get("/parking/search", params={**NORTH, "at": T(MON, 12, 6)}).json()
    item = next(i for i in found["items"] if i["id"] == s["id"])
    assert item["available_text"] == "Available - seen free 6 min ago" and item["photo_url"]
    assert s["id"] not in ids(T(MON, 12, 21))                                     # 20-minute window
    client.post(f"/parking-slots/{s['id']}/feedback", headers=u["dev"], json={"value": "free", "at": T(MON, 12, 15)})
    assert s["id"] in ids(T(MON, 12, 30))                                         # seen free again at 12:15
    client.post(f"/parking-slots/{s['id']}/feedback", headers=u["dev"], json={"value": "taken", "at": T(MON, 12, 31)})
    assert s["id"] not in ids(T(MON, 12, 32))
    later = client.get("/parking/search", params={**NORTH, "start": T(TUE, 10), "types": "street"}).json()
    assert later["count"] == 0 and later["mode"] == "later"


def test_street_ai_path(client, u, monkeypatch):
    monkeypatch.setattr(nebius, "vlm_json", fake_vlm("green", 2, signs=[{"text": "NO STOPPING", "kind": "no_stopping"}]))
    now = T(MON, 13)
    up = upload(client, u["dev"], True, now).json()
    assert up["ai"] == {"cars_fit": 2, "curb_color": "green", "spot_colors": ["green", "green"], "meter_seen": True,
                        "no_parking_zone": "not_sure", "driveway": False}
    assert up["rules"]["street"].startswith("Lombard St")
    same = client.post("/parking-slots/street", headers=u["dev"], json={"photo_id": up["photo_id"], **NORTH, **up["ai"], "at": now})
    assert same.json()["details_source"] == "ai"
    up2 = upload(client, u["dev"], True, now).json()
    edited = client.post("/parking-slots/street", headers=u["dev"],
                         json={"photo_id": up2["photo_id"], **NORTH, **{**up2["ai"], "cars_fit": 1, "spot_colors": ["green"], "no_parking_zone": "no"}, "at": now})
    assert edited.json()["details_source"] == "ai_edited"


def test_ai_feedback_from_corrections(client, db, tmp_path):
    """The 2 AI spots above: one confirmed as is, one corrected (cars 2->1, no-parking not_sure->no)."""
    from app.services import ai_feedback
    r = client.get("/park/ai-accuracy").json()
    assert r["samples"] == 2 and r["fully_correct"] == 1
    f = r["fields"]
    assert (f["cars_fit"]["correct"], f["curb_color"]["correct"], f["no_parking_zone"]["correct"]) == (1, 2, 1)
    assert f["spot_colors"]["correct"] == 1                           # 2 green spaces -> 1
    assert r["curb_confusion"] == {"green": {"green": 2}} and r["cars_fit_mean_abs_error"] == 0.5
    assert r["weak_fields"] == [] and "Only 2" in r["note"]            # too few samples to flag anything
    out = tmp_path / "fb.jsonl"
    assert ai_feedback.export_jsonl(db, out) == 2
    rows = [__import__("json").loads(x) for x in out.read_text().splitlines()]
    assert sorted(rows[1]["corrected_fields"]) == ["cars_fit", "no_parking_zone", "spot_colors"] and rows[1]["label"]["cars_fit"] == 1


@pytest.mark.parametrize("change, msg", [({"no_parking_zone": "yes"}, "no-parking zone"),
                                         ({"driveway": True}, "driveway"),
                                         ({"curb_color": "red"}, "Red curb"),
                                         ({"curb_color": "yellow"}, "Yellow curb"),
                                         ({"curb_color": "unknown"}, "Pick the curb color"),
                                         ({"cars_fit": 2, "spot_colors": ["grey"]}, "one curb color per space")])
def test_street_refusals(client, u, change, msg):
    up = upload(client, u["dana"], False, T(MON, 14)).json()
    r = client.post("/parking-slots/street", headers=u["dana"],
                    json={"photo_id": up["photo_id"], **NORTH, **{**ANSWERS, **change}, "at": T(MON, 14)})
    assert r.status_code == 422 and msg in r.json()["detail"]


def test_street_blue_and_mixed_spaces(client, u, monkeypatch):
    """Blue = disabled placard only: shared (not refused) and labeled. Mixed spaces keep one color each."""
    now = T(MON, 15)
    monkeypatch.setattr(nebius, "vlm_json", fake_vlm("blue", 1))
    up = upload(client, u["dana"], True, now).json()
    assert up["ai"]["spot_colors"] == ["blue"] and up["rules"]["verdict"] != "illegal"     # checked as a placard holder
    blue = client.post("/parking-slots/street", headers=u["dana"], json={"photo_id": up["photo_id"], **NORTH, **up["ai"], "at": now})
    assert blue.status_code == 201, blue.text
    b = blue.json()
    assert b["placard_only"] and b["spaces_text"] == "1 disabled placard only" and b["curb_color"] == "blue"

    up2 = upload(client, u["dana"], False, now).json()
    mixed = client.post("/parking-slots/street", headers=u["dana"], json={
        "photo_id": up2["photo_id"], **NORTH, **{**ANSWERS, "cars_fit": 2, "curb_color": None, "spot_colors": ["blue", "grey"]},
        "at": now}).json()
    assert mixed["spot_colors"] == ["blue", "grey"] and mixed["curb_color"] == "grey"
    assert mixed["spaces_text"] == "1 regular, 1 disabled placard only" and not mixed["placard_only"]

    items = {i["id"]: i for i in client.get("/parking/search", params={**NORTH, "at": T(MON, 15, 5), "types": "street"}).json()["items"]}
    assert items[b["id"]]["available_text"].startswith("Disabled placard only")
    assert items[mixed["id"]]["available_text"].startswith("Available") and items[mixed["id"]]["accessible_spaces"] == 1


# ------------------------------------------------------------------ parking meters (DataSF) for uploaded spots
def test_meter_candidates_and_details(db):
    """Meters in the lane: same side of the same block, from GPS only (the south-side meter is excluded)."""
    from app.services import meters
    now = datetime.fromisoformat(T(MON, 10))
    ms = meters.candidates(db, NORTH["lat"], NORTH["lng"], now)
    assert [m["post_id"] for m in ms] == ["LOM-N1"] and ms[0]["suggested"] and ms[0]["side"] == "North"
    n1 = ms[0]
    assert n1["paid_now"] and n1["rate_now"] == 3.0 and n1["time_limit_minutes"] == 120 and n1["car_meter"]
    assert n1["now_text"] == "Paid now: $3.00/hr, 2 hr limit until 6:00 PM"
    assert n1["schedule"] == ["Mon-Sat 9:00 AM-6:00 PM: Paid, $3.00/hr, 2 hr limit"]
    early = meters.candidates(db, NORTH["lat"], NORTH["lng"], datetime.fromisoformat(T(MON, 7)))[0]
    assert early["now_text"] == "Free now. Paid from 9:00 AM today ($3.00/hr)" and not early["paid_now"]
    south = meters.candidates(db, SOUTH["lat"], SOUTH["lng"], now)
    assert [m["post_id"] for m in south] == ["LOM-S1"] and south[0]["cap_meaning"] == "commercial vehicles only"
    assert meters.get(db, "LOM-S1", NORTH["lat"], NORTH["lng"], now) is None          # other side of the street


def test_street_spot_with_meter(client, u, monkeypatch):
    now = T(MON, 10, 30)
    monkeypatch.setattr(nebius, "vlm_json", fake_vlm_v3(
        [{"position": "center", "length_vs_car": "about_one_car", "blocked_by": "none", "curb_painted": False,
          "curb_color": "grey", "confidence": 0.9}]))
    up = upload(client, u["dev"], True, now).json()
    assert up["ai"]["meter_seen"] is True and [m["post_id"] for m in up["meters"]] == ["LOM-N1"]
    base = {"photo_id": up["photo_id"], **NORTH, **{**ANSWERS, "meter_seen": True}, "at": now}
    wrong = client.post("/parking-slots/street", headers=u["dev"], json={**base, "meter_post_id": "LOM-S1"})
    assert wrong.status_code == 201 and wrong.json()["meter_post_id"] == "LOM-N1"          # never blocks: lane meter used
    up = upload(client, u["dev"], True, now).json()
    base = {**base, "photo_id": up["photo_id"]}
    s = client.post("/parking-slots/street", headers=u["dev"], json=base).json()          # no pick -> suggested meter
    assert s["meter_post_id"] == "LOM-N1" and s["meter"]["rate_now_text"] == "$3.00/hr"
    assert client.get(f"/parking-slots/{s['id']}").json()["meter"]["schedule"][0].startswith("Mon-Sat 9:00 AM-6:00 PM")
    assert [m["post_id"] for m in client.get("/park/meters", params=SOUTH).json()] == ["LOM-S1"] and s["meter_note"].startswith("Meter LOM-N1")


def test_street_meter_not_found_and_rules_never_block(client, u, monkeypatch):
    """Meter seen but no city meter in the lane -> saved as 'meter present'; illegal now -> saved with a warning."""
    from app.services import meters
    monkeypatch.setattr(meters, "candidates", lambda *a, **k: [])
    now = T(TUE, 6, 30)                                                   # north side street sweeping 6-8 AM
    up = upload(client, u["dev"], False, now).json()
    r = client.post("/parking-slots/street", headers=u["dev"],
                    json={"photo_id": up["photo_id"], **NORTH, **{**ANSWERS, "meter_seen": True}, "at": now})
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["meter_seen"] and b["meter_post_id"] is None and b["meter_note"] == "Parking meter at this spot"
    assert b["rules"]["verdict"] == "illegal" and "Check the signs" in b["rules_warning"]


# ------------------------------------------------------------------ Train tab (admins)
def fake_vlm_v3(gaps, **extra):
    def _f(image, prompt, schema, **kw):
        fake_vlm_v3.prompts.append(prompt)
        return nebius.NebiusResult(data={
            "scene_description": "test", "is_street_parking_photo": True, "photo_quality": "good",
            "curb_main_painted": False, "curb_main_color": "grey", "paint_evidence": "plain concrete",
            "curb_cut_or_driveway": False, "gaps": gaps, "curb_stencil_text": [], "signs": [],
            "parking_meter_visible": True, "fire_hydrant_visible": False, "bus_zone_visible": False,
            "crosswalk_or_corner_visible": False, "bike_lane_or_obstruction_visible": False,
            "construction_or_temporary_signs_visible": False, "notes": "", **extra},
            model="fake-v3", json_mode="json_schema", latency_ms=1, raw_text="")
    return _f


fake_vlm_v3.prompts = []


def test_trainer_flow(client, u, monkeypatch):
    import time
    from app.services import training
    assert client.post("/trainer/analyze", headers=u["dana"], files={"photo": ("t.jpg", JPG, "image/jpeg")}).status_code == 403
    # the AI says a drive-through apron is one free space
    one_gap = [{"position": "center", "length_vs_car": "about_one_car", "blocked_by": "none", "curb_painted": False,
                "curb_color": "grey", "confidence": 0.8}]
    monkeypatch.setattr(nebius, "vlm_json", fake_vlm_v3(one_gap))
    a = client.post("/trainer/analyze", headers=u["admin"], files={"photo": ("t.jpg", JPG, "image/jpeg")}).json()
    assert a["ai"]["empty_spaces"] == 1 and len(a["questions"]) == 16
    gold = {**a["ai"], "empty_spaces": 0, "space_colors": [], "curb_cut_or_driveway": True, "no_parking_sign": "no"}
    lesson = "A sloped curb with a wide concrete apron in front of a business is a drive-through, not a parking space"
    bad = client.post("/trainer/examples", headers=u["admin"], json={"photo_id": a["photo_id"], "labels": {**gold, "empty_spaces": 2}})
    assert bad.status_code == 422 and "one curb color per empty space" in bad.json()["detail"]
    ex = client.post("/trainer/examples", headers=u["admin"],
                     json={"photo_id": a["photo_id"], "labels": gold, "lesson": lesson, "teach": True}).json()
    assert ex["total"] == 14 and ex["correct"] == 11 and ex["lesson_active"]
    assert set(ex["wrong"]) == {"How many empty spaces where a whole car can legally park?", "Curb color of each empty space",
                                "Driveway, drive-through, garage entrance or sloped curb (curb cut)?"}
    assert training.current_lessons() == [lesson]

    # the lesson is now part of the prompt; the corrected AI answers right on a re-test
    monkeypatch.setattr(nebius, "vlm_json", fake_vlm_v3([], curb_cut_or_driveway=True))
    client.post("/trainer/analyze", headers=u["admin"], files={"photo": ("t.jpg", JPG, "image/jpeg")})
    assert fake_vlm_v3.prompts[-1].endswith(lesson)
    run = client.post("/trainer/evaluate", headers=u["admin"]).json()
    for _ in range(50):
        sc = client.get("/trainer/score", headers=u["admin"]).json()
        if sc["runs"] and sc["runs"][0]["status"] != "running":
            break
        time.sleep(0.1)
    r = sc["runs"][0]
    assert r["id"] == run["run_id"] and r["status"] == "done" and r["baseline"] == round(11 / 14, 3) and r["score"] == 1.0
    assert sc["examples"] == 1 and sc["per_question"]["curb_cut_or_driveway"]["accuracy"] == 0.0 and sc["lessons"] == [lesson]
    off = client.patch(f"/trainer/examples/{ex['id']}", headers=u["admin"], json={"lesson_active": False}).json()
    assert not off["lesson_active"] and training.current_lessons() == []


# ------------------------------------------------------------------ misc
def test_profile_payments_support_info(client, u):
    me = client.get("/users/me", headers=u["dana"]).json()
    assert me["vehicle_make"] == "Toyota" and me["seller_status"] == "none" and me["spots_shared"] >= 1
    assert client.post("/users/me/payment-methods", headers=u["dana"], json={"brand": "visa", "last4": "4242424242424242"}).status_code == 422
    pm = client.post("/users/me/payment-methods", headers=u["dana"], json={"brand": "amex", "last4": "1005"}).json()["methods"]
    amex = next(m for m in pm if m["brand"] == "amex")
    pm = client.post(f"/users/me/payment-methods/{amex['id']}/default", headers=u["dana"]).json()["methods"]
    assert pm[0]["brand"] == "amex" and pm[0]["is_default"]
    pm = client.delete(f"/users/me/payment-methods/{amex['id']}", headers=u["dana"]).json()["methods"]
    assert len(pm) == 1 and pm[0]["is_default"]
    assert client.get("/users/me", headers=u["admin"]).json()["is_admin"]
    assert len(client.get("/support").json()["faq"]) >= 4
    info = client.get("/park/info").json()
    assert [c["color"] for c in info["curb_colors"]] == ["red", "yellow", "white", "green", "blue", "grey"]
    assert "uncertain" in info["disclaimer"]


def test_admin_ingest_requires_admin(client, u):
    assert client.get("/admin/ingest/status", headers=u["dana"]).status_code == 403
    assert client.get("/admin/ingest/status", headers=u["admin"]).status_code == 200


def teardown_module():
    for sub in ("street", "places", "training"):
        for p in Path("uploads", sub).glob("*"):
            p.unlink()
