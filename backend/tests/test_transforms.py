"""Unit tests for DataSF row transforms (offline)."""
import json
from datetime import date
from pathlib import Path

import pytest

from app.ingest import transforms as t
from app.ingest.schema import SPECS

ROWS = json.loads((Path(__file__).parent / "fixtures" / "datasf_rows.json").read_text())
TODAY = date(2026, 11, 23)


@pytest.mark.parametrize("raw, expected", [
    ("Mon", 0), ("Tues", 1), ("Tue", 1), ("tu", 1), ("Wed", 2), ("Thurs", 3), ("Th", 3), ("Fri", 4), ("Sa", 5),
    ("Sunday", 6), ("Holiday", None), (None, None),
])
def test_day_num(raw, expected):
    assert t.day_num(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("9:00", 540), ("4:30", 270), ("0:00", 0), ("24:00", 1440), ("9am", 540), ("6pm", 1080), ("12am", 0),
    ("12:30 PM", 750), ("", None), ("abc", None), ("25:00", None),
])
def test_clock_to_min(raw, expected):
    assert t.clock_to_min(raw) == expected


@pytest.mark.parametrize("raw, expected", [("900", 540), ("2100", 1260), ("0", 0), ("2400", 1440), ("975", None), (None, None)])
def test_hhmm_to_min(raw, expected):
    assert t.hhmm_to_min(raw) == expected


def test_geometry_rejects_swapped_lat_lng():
    geom, why = t.clean_geometry({"type": "Point", "coordinates": [37.79, -122.39]}, {"Point"})
    assert geom is None and why == "outside_sf_or_swapped"


def test_sweeping_rows():
    good, why = t.street_sweeping(ROWS["street_sweeping"][1])
    assert why is None
    assert good["weekday_num"] == 1 and good["from_hour"] == 13 and good["to_hour"] == 15
    assert (good["week1"], good["week2"], good["week3"], good["week4"], good["week5"]) == (1, 0, 1, 0, 1)
    assert good["cnn_side"] == "R"
    assert t.street_sweeping(ROWS["street_sweeping"][2]) == (None, "no_geometry")
    assert t.street_sweeping(ROWS["street_sweeping"][3]) == (None, "outside_sf_or_swapped")


def test_meter_pay_station_dash_is_null():
    row, _ = t.parking_meters(ROWS["parking_meters"][0])
    assert row["pay_station_id"] is None and row["jurisdiction"] == "SFMTA"


def test_meter_falls_back_to_lat_lng_columns():
    row, why = t.parking_meters(ROWS["parking_meters"][1])
    assert why is None
    assert json.loads(row["location"])["coordinates"] == [-122.4192383976, 37.766662198]
    assert t.parking_meters(ROWS["parking_meters"][2])[1] == "no_geometry"


def test_meter_policies():
    rows = ROWS["meter_policies"]
    op, why = t.meter_policies(rows[2], TODAY)
    assert why is None
    assert (op["day_num"], op["start_min"], op["end_min"]) == (0, 540, 720)
    assert op["hourly_rate"] == 5.75 and op["time_limit_minutes"] == 240 and op["schedule_type"] == "OP"
    assert t.meter_policies(rows[0], TODAY)[0]["hourly_rate"] is None       # FREE window has no rate
    assert t.meter_policies(rows[3], TODAY) == (None, "expired")


def test_regulations():
    row, why = t.parking_regs(ROWS["parking_regs"][0])
    assert why is None
    assert (row["begin_min"], row["end_min"], row["hr_limit"]) == (540, 1080, 2.0)
    assert row["length_ft"] == 605 and row["hours_raw"] == "900-1800"
    assert t.parking_regs(ROWS["parking_regs"][2]) == (None, "no_geometry")


@pytest.mark.parametrize("key", list(SPECS))
def test_transform_output_matches_table_columns(key):
    """Every column the INSERT uses must be produced by the transform, and vice versa."""
    fn = t.TRANSFORMS[key]
    row, why = fn(ROWS[key][0], TODAY) if key == "meter_policies" else fn(ROWS[key][0])
    assert why is None
    assert set(row) == set(SPECS[key].columns)
