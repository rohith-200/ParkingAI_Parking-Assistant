"""Offline unit tests for v2 helpers: prices, opening hours/days, booking phases, AI -> form mapping."""
from datetime import datetime

import pytest
from fastapi import HTTPException

from app import security
from app.services import bookings as bk
from app.services.prompts import SpotAnalysis
from app.services.slots import check_open, days_text, hours_fields, open_interval, price_quote
from app.services.street import ai_details


def place(pph="4.00", ppd="30.00", o=420, c=1320, h24=False, days="0,1,2,3,4,5"):
    return {"price_per_hour": pph, "price_per_day": ppd, "is_24h": h24, "open_min": o, "close_min": c, "open_days": days}


D = datetime(2026, 12, 7)    # a Monday


def at(day_offset, h, m=0):
    return D.replace(day=D.day + day_offset, hour=h, minute=m)


# ------------------------------------------------------------------ prices
@pytest.mark.parametrize("start, end, total", [
    (at(0, 10), at(0, 12), 8.00),            # 2 h x $4
    (at(0, 10), at(0, 20), 30.00),           # 10 h would be $40 -> capped at 1 day $30
    (at(0, 10), at(1, 12), 38.00),           # 1 day + 2 h
    (at(0, 10), at(3, 10), 90.00),           # 3 days
    (at(0, 10), at(0, 10, 30), 2.00),        # 30 min
])
def test_price_with_daily_rate(start, end, total):
    assert price_quote(place(), start, end)["total"] == total


def test_price_hourly_only():
    q = price_quote(place(ppd=None), at(0, 9), at(0, 11, 30))
    assert q["total"] == 10.00 and q["breakdown"] == "2.5 h x $4.00"


# ------------------------------------------------------------------ hours and days
def test_open_days_and_hours():
    p = place()                                           # Mon-Sat 7:00-22:00
    assert open_interval(p, at(0, 12)) is not None
    assert open_interval(p, at(6, 12)) is None            # Sunday closed
    assert check_open(p, at(0, 20), at(0, 23)) == "It closes at 10:00 PM: choose an earlier end time"
    assert "Closed at that time" in check_open(p, at(6, 10), at(6, 11))


def test_overnight_hours_respect_the_opening_day():
    p = place(o=1320, c=360, days="4")                    # Fri 22:00 -> Sat 06:00 only
    assert open_interval(p, at(5, 3)) is not None         # Sat 3 AM: opened Friday night
    assert open_interval(p, at(4, 3)) is None             # Fri 3 AM: Thursday not open


def test_24h_with_closed_days():
    p = place(h24=True, o=None, c=None, days="0,1,2,3,4")
    assert check_open(p, at(0, 8), at(1, 8)) is None
    assert check_open(p, at(4, 20), at(5, 10)).startswith("Closed on Sat")


def test_hours_fields_validation():
    assert hours_fields(True, None, None)["is_24h"] == 1
    with pytest.raises(HTTPException):
        hours_fields(False, "08:00", "08:00")
    with pytest.raises(HTTPException):
        hours_fields(False, "8am", "10pm")
    assert days_text("0,1,2,3,4") == "Mon-Fri" and days_text("5,6") == "Sat, Sun"


# ------------------------------------------------------------------ booking phases
def test_phase_from_clock():
    b = {"status": "booked", "start_time": at(0, 10), "end_time": at(0, 12)}
    assert bk.phase(b, at(0, 9)) == "upcoming"
    assert bk.phase(b, at(0, 11)) == "current"
    assert bk.phase(b, at(0, 12)) == "past"
    assert bk.phase({**b, "status": "cancelled"}, at(0, 9)) == "cancelled"


# ------------------------------------------------------------------ AI answers -> the same 5 questions
def test_ai_details_never_says_no_parking_yes():
    spot = SpotAnalysis.model_validate({
        "is_street_parking_photo": True, "empty_slots": 2,
        "slots": [{"position": "left", "curb_painted": True, "curb_color": "green", "confidence": 0.9}],
        "signs": [{"text": "NO STOPPING", "kind": "no_stopping"}], "parking_meter_visible": True,
        "driveway_visible": False})
    assert ai_details(spot) == {"cars_fit": 2, "curb_color": "green", "spot_colors": ["green", "green"],
                                "meter_seen": True, "no_parking_zone": "not_sure", "driveway": False}


def test_ai_details_one_color_per_space():
    spot = SpotAnalysis.model_validate({
        "is_street_parking_photo": True, "empty_slots": 3,
        "slots": [{"position": "left", "curb_painted": True, "curb_color": "blue", "confidence": 0.9},
                  {"position": "center", "curb_painted": False, "curb_color": "grey", "confidence": 0.8},
                  {"position": "right", "curb_painted": False, "curb_color": "green", "confidence": 0.4}]}).normalized()
    d = ai_details(spot)
    assert d["spot_colors"] == ["blue", "grey", "grey"]           # unpainted can't be green (guardrail)
    assert d["cars_fit"] == 3 and d["curb_color"] == "grey"        # card shows the first regular space


def test_spaces_summary():
    from app.services.slots import spaces_summary
    assert spaces_summary(["grey", "blue"]) == {"accessible_spaces": 1, "regular_spaces": 1, "placard_only": False,
                                                "spaces_text": "1 regular, 1 disabled placard only"}
    assert spaces_summary(["blue"])["placard_only"] is True


def test_admin_from_env(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "admin_emails", "Boss@Example.com, other@x.com")
    assert security.CurrentUser(1, "a", "boss@example.com", "driver").is_admin
    assert not security.CurrentUser(2, "b", "someone@example.com", "driver").is_admin
