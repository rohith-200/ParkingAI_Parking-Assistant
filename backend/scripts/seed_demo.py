"""Demo data near Lombard St (Marina), so the Find tab has results to show.

Run from backend/:
    python -m scripts.seed_demo              # 2 approved places (garage + hotel) + 1 driver account
    python -m scripts.seed_demo --street     # also share 2 fresh street spots (visible for 20 minutes)

Accounts (password demo1234):
    driver@demo.parkingai.app   - a driver to book with
    garage@demo.parkingai.app   - seller of "Marina Garage" (seller console unlocked)
    hotel@demo.parkingai.app    - seller of "Lombard Inn parking"
Safe to run again: existing demo accounts and places are reused.
"""
from __future__ import annotations

import argparse
import io

from PIL import Image, ImageDraw
from sqlalchemy import text

from app.app_schema import ensure_app_schema
from app.database import engine
from app.security import CurrentUser, hash_password
from app.services import sellers, street

PASSWORD = "demo1234"
PLACES = [
    {"email": "garage@demo.parkingai.app", "name": "Maria Lopez", "color": (21, 101, 192),
     "form": {"contact_name": "Maria Lopez", "phone": "4155550101", "email": "garage@demo.parkingai.app",
              "business_name": "Marina Garage", "business_type": "garage", "business_type_other": None,
              "address": "2055 Lombard St, San Francisco", "lat": 37.79955, "lng": -122.43390, "total_slots": 12,
              "description": "Covered garage, 2 blocks from Chestnut St shops.",
              "rules_text": "Show your booking code at the gate. Max height 6'8\". No overnight RVs.",
              "is_24h": False, "open_time": "06:00", "close_time": "23:00", "open_days": [0, 1, 2, 3, 4, 5, 6],
              "price_per_hour": 6, "price_per_day": 32, "agreed": True}},
    {"email": "hotel@demo.parkingai.app", "name": "Sam Patel", "color": (106, 27, 154),
     "form": {"contact_name": "Sam Patel", "phone": "4155550102", "email": "hotel@demo.parkingai.app",
              "business_name": "Lombard Inn", "business_type": "hotel", "business_type_other": None,
              "address": "2230 Lombard St, San Francisco", "lat": 37.79935, "lng": -122.43700, "total_slots": 4,
              "description": "Hotel lot behind the building. Open to non-guests.",
              "rules_text": "Enter from Pierce St. Park in spaces marked GUEST and leave your code on the dashboard.",
              "is_24h": True, "open_time": None, "close_time": None, "open_days": [0, 1, 2, 3, 4, 5, 6],
              "price_per_hour": 4, "price_per_day": 25, "agreed": True}},
]
STREET = [(37.80004, -122.43520, 2, "grey"), (37.80010, -122.43310, 1, "green")]


def _photo(label: str, color: tuple[int, int, int]) -> bytes:
    img = Image.new("RGB", (800, 500), color)
    d = ImageDraw.Draw(img)
    d.rectangle([60, 300, 740, 460], fill=(60, 60, 60))
    for x in range(100, 740, 160):
        d.rectangle([x, 310, x + 8, 450], fill=(240, 240, 240))
    d.text((60, 60), label, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()


def _user(c, email: str, name: str) -> int:
    r = c.execute(text("SELECT id FROM users WHERE email = :e"), {"e": email}).first()
    if r:
        return r[0]
    return c.execute(text("INSERT INTO users (name, email, password_hash, phone, vehicle_make, vehicle_model, "
                          "vehicle_color, license_plate) VALUES (:n, :e, :p, '4155550100', 'Toyota', 'Prius', "
                          "'Silver', '8DEMO01')"), {"n": name, "e": email, "p": hash_password(PASSWORD)}).lastrowid


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--street", action="store_true", help="also share fresh street spots (shown for 20 min)")
    args = ap.parse_args()
    ensure_app_schema(engine)
    with engine.begin() as c:
        driver_id = _user(c, "driver@demo.parkingai.app", "Demo Driver")
    for p in PLACES:
        with engine.begin() as c:
            uid = _user(c, p["email"], p["name"])
            app = c.execute(text("SELECT id, status FROM seller_applications WHERE user_id = :u ORDER BY id DESC LIMIT 1"),
                            {"u": uid}).first()
        me = CurrentUser(id=uid, name=p["name"], email=p["email"], role="driver")
        if app and app[1] == "approved":
            print(f"= {p['form']['business_name']}: already live")
            continue
        if not app:
            app_id = sellers.apply(engine, me, p["form"], [_photo(p["form"]["business_name"], p["color"])])["application"]["id"]
        else:
            app_id = app[0]
        sellers.approve(engine, app_id, admin_id=None, note="demo data")
        print(f"+ {p['form']['business_name']}: approved (application #{app_id})")
    if args.street:
        for lat, lng, n, curb in STREET:
            up = street.upload_photo(engine, _photo("Street spot", (90, 110, 90)), lat, lng, analyze=False)
            try:
                s = street.save(engine, driver_id, up["photo_id"], lat, lng,
                                {"cars_fit": n, "curb_color": curb, "meter_seen": curb == "grey",
                                 "no_parking_zone": "no", "driveway": False})
                print(f"+ street spot #{s['id']} {s['name']} ({s['rules']['verdict']})")
            except Exception as exc:  # noqa: BLE001 - e.g. illegal right now (street sweeping)
                print(f"- street spot at {lat},{lng} not shared: {getattr(exc, 'detail', exc)}")
    print(f"\nLog in with driver@demo.parkingai.app / {PASSWORD} (or a seller account) to try it.")


if __name__ == "__main__":
    main()
