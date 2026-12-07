"""Turn raw DataSF rows into the rows we store.

Each transform returns (row_dict, None) to keep a row, or (None, reason) to skip it.
They are pure functions (no DB, no network) so they are easy to unit test.

Normalized forms used everywhere in the app:
- day numbers: Monday=0 ... Sunday=6 (same as Python's date.weekday())
- times of day: minutes after midnight, 0..1440 (e.g. "9:00" -> 540, "2100" -> 1260)
- geometry: GeoJSON string, longitude first, validated to be inside San Francisco
"""
from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

Row = dict[str, Any]
Result = tuple[Row | None, str | None]

# Fields each transform relies on. The field-listing test asserts these still exist.
REQUIRED_FIELDS: dict[str, list[str]] = {
    "street_sweeping": ["cnn", "weekday", "fromhour", "tohour", "week1", "week2", "week3", "week4", "week5",
                        "holidays", "cnnrightleft", "blockside", "line"],
    "parking_meters": ["post_id", "active_meter_flag", "cap_color", "street_name", "latitude", "longitude"],
    "meter_policies": ["postid", "dayofweek", "starttime", "endtime", "scheduletype", "startdate", "enddate"],
    "parking_regs": ["objectid", "regulation", "days", "hrs_begin", "hrs_end", "hrlimit", "shape"],
}

# Generous box around San Francisco (incl. Treasure Island). Catches swapped lat/lng.
SF_LON = (-122.56, -122.32)
SF_LAT = (37.69, 37.84)

_DAYS = {
    "mo": 0, "mon": 0, "monday": 0,
    "tu": 1, "tue": 1, "tues": 1, "tuesday": 1,
    "we": 2, "wed": 2, "wednesday": 2,
    "th": 3, "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fr": 4, "fri": 4, "friday": 4,
    "sa": 5, "sat": 5, "saturday": 5,
    "su": 6, "sun": 6, "sunday": 6,
}


# ------------------------------------------------------------------ small parsers
def day_num(value: Any) -> int | None:
    if value is None:
        return None
    return _DAYS.get(str(value).strip().lower().rstrip("."))


def to_int(value: Any) -> int | None:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def to_float(value: Any) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def to_flag(value: Any) -> int:
    """'1', 1, 'Y', 'yes', True -> 1 ; everything else -> 0"""
    return 1 if str(value).strip().lower() in {"1", "y", "yes", "true", "t"} else 0


def clock_to_min(value: Any) -> int | None:
    """'9:00' -> 540, '4:30' -> 270, '24:00' -> 1440, '9:00 AM' -> 540, '9pm' -> 1260."""
    if value is None:
        return None
    s = str(value).strip().lower().replace(" ", "")
    if not s:
        return None
    suffix = None
    if s.endswith(("am", "pm")):
        suffix, s = s[-2:], s[:-2]
    try:
        if ":" in s:
            h, m = s.split(":")[:2]
            hours, minutes = int(h), int(m)
        else:
            hours, minutes = int(s), 0
    except ValueError:
        return None
    if suffix == "pm" and hours < 12:
        hours += 12
    if suffix == "am" and hours == 12:
        hours = 0
    total = hours * 60 + minutes
    return total if 0 <= total <= 1440 else None


def hhmm_to_min(value: Any) -> int | None:
    """Regulation style: '900' -> 540, '2100' -> 1260, '0' -> 0, '2400' -> 1440."""
    n = to_int(value)
    if n is None:
        return None
    hours, minutes = divmod(n, 100)
    total = hours * 60 + minutes
    return total if 0 <= minutes < 60 and 0 <= total <= 1440 else None


def to_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)[:19]).date()
    except ValueError:
        return None


def _in_sf(lon: float, lat: float) -> bool:
    return SF_LON[0] <= lon <= SF_LON[1] and SF_LAT[0] <= lat <= SF_LAT[1]


def clean_geometry(geom: Any, allowed: set[str]) -> tuple[str | None, str | None]:
    """Validate a GeoJSON geometry; return (geojson_string, None) or (None, reason)."""
    if isinstance(geom, str):
        try:
            geom = json.loads(geom)
        except json.JSONDecodeError:
            return None, "geometry_not_json"
    if not isinstance(geom, dict) or "coordinates" not in geom:
        return None, "no_geometry"
    gtype = geom.get("type")
    if gtype not in allowed:
        return None, f"geometry_type_{gtype}"

    coords = geom["coordinates"]
    if gtype == "Point":
        points, lines = [coords], []
    elif gtype == "LineString":
        points, lines = coords, [coords]
    else:  # MultiLineString
        lines = coords
        points = [p for line in coords for p in line]

    try:
        if any(len(line) < 2 for line in lines) or not points:
            return None, "geometry_too_short"
        if not all(_in_sf(float(p[0]), float(p[1])) for p in points):
            return None, "outside_sf_or_swapped"
    except (TypeError, ValueError, IndexError):
        return None, "bad_coordinates"
    return json.dumps({"type": gtype, "coordinates": coords}, separators=(",", ":")), None


def _raw(row: dict) -> str:
    return json.dumps({k: v for k, v in row.items() if not k.startswith(":@computed")}, separators=(",", ":"))


# ------------------------------------------------------------------ transforms
def street_sweeping(r: dict) -> Result:
    if not r.get("cnn"):
        return None, "no_cnn"
    geom, why = clean_geometry(r.get("line"), {"LineString", "MultiLineString"})
    if why:
        return None, why
    from_h, to_h = to_int(r.get("fromhour")), to_int(r.get("tohour"))
    if from_h is None or to_h is None:
        return None, "no_hours"
    return {
        "block_sweep_id": r.get("blocksweepid"),
        "cnn": str(r["cnn"]),
        "corridor": r.get("corridor"),
        "limits": r.get("limits"),
        "block_side": r.get("blockside"),
        "cnn_side": (r.get("cnnrightleft") or "")[:1] or None,
        "schedule_label": r.get("fullname"),        # e.g. "Tuesday" or "Wed 2nd & 4th" (for display)
        "weekday_raw": r.get("weekday"),
        "weekday_num": day_num(r.get("weekday")),   # None for e.g. "Holiday"
        "from_hour": from_h,
        "to_hour": to_h,
        "week1": to_flag(r.get("week1")),
        "week2": to_flag(r.get("week2")),
        "week3": to_flag(r.get("week3")),
        "week4": to_flag(r.get("week4")),
        "week5": to_flag(r.get("week5")),
        "holidays": to_flag(r.get("holidays")),
        "geom": geom,
        "raw": _raw(r),
    }, None


def parking_meters(r: dict) -> Result:
    if not r.get("post_id"):
        return None, "no_post_id"
    geom, why = clean_geometry(r.get("shape"), {"Point"})
    if why:  # fall back to latitude/longitude columns
        lat, lon = to_float(r.get("latitude")), to_float(r.get("longitude"))
        if lat is None or lon is None:
            return None, why
        geom, why = clean_geometry({"type": "Point", "coordinates": [lon, lat]}, {"Point"})
        if why:
            return None, why
    return {
        "post_id": r["post_id"],
        "street_name": r.get("street_name"),
        "street_num": r.get("street_num"),
        "blockface_id": r.get("blockface_id"),
        "street_seg_ctrln_id": r.get("street_seg_ctrln_id"),
        "cap_color": r.get("cap_color"),
        "active_meter_flag": r.get("active_meter_flag"),
        "meter_type": r.get("meter_type"),           # SS single-space, MS multi-space (pay station)
        "pay_station_id": None if r.get("ms_pay_station_id") in (None, "", "-") else r.get("ms_pay_station_id"),
        "jurisdiction": r.get("jurisdiction"),       # SFMTA or PORT
        "on_offstreet_type": r.get("on_offstreet_type"),
        "neighborhood": r.get("analysis_neighborhood"),
        "location": geom,
        "raw": _raw(r),
    }, None


def meter_policies(r: dict, today: date | None = None) -> Result:
    today = today or date.today()
    if not r.get("postid"):
        return None, "no_post_id"
    end = to_date(r.get("enddate"))
    if end and end < today:
        return None, "expired"
    dn = day_num(r.get("dayofweek"))
    if dn is None:
        return None, "bad_day"
    start_min, end_min = clock_to_min(r.get("starttime")), clock_to_min(r.get("endtime"))
    if start_min is None or end_min is None:
        return None, "bad_time"
    return {
        "post_id": r["postid"],
        "parking_space_id": r.get("parkingspaceid"),
        "day_raw": r.get("dayofweek"),
        "day_num": dn,
        "start_min": start_min,
        "end_min": end_min,
        "schedule_type": r.get("scheduletype"),
        "hourly_rate": to_float(r.get("hourlyrate")),
        "time_limit_minutes": to_int(r.get("timelimitminutes")),
        "start_date": to_date(r.get("startdate")),
        "end_date": end,
        # no raw JSON here: ~885k rows, a raw copy would add hundreds of MB for nothing
    }, None


def parking_regs(r: dict) -> Result:
    geom, why = clean_geometry(r.get("shape"), {"LineString", "MultiLineString"})
    if why:
        return None, why
    if not r.get("regulation"):
        return None, "no_regulation"
    return {
        "objectid": to_int(r.get("objectid")),
        "regulation": r.get("regulation"),
        "reg_details": (r.get("regdetails") or "")[:500] or None,
        "agency": r.get("agency"),                    # who may park with a Government permit
        "days": r.get("days"),
        "hours_raw": r.get("hours"),
        "begin_min": hhmm_to_min(r.get("hrs_begin")),
        "end_min": hhmm_to_min(r.get("hrs_end")),
        "hr_limit": to_float(r.get("hrlimit")),
        "length_ft": to_int(r.get("length_ft")),      # length_ft / ~20 = rough number of car spaces
        "rpp_area1": r.get("rpparea1"),
        "rpp_area2": r.get("rpparea2"),
        "rpp_area3": r.get("rpparea3"),
        "exceptions": (r.get("exceptions") or "")[:500] or None,
        "from_time": r.get("from_time"),
        "to_time": r.get("to_time"),
        "neighborhood": r.get("analysis_neighborhood"),
        "geom": geom,
        "raw": _raw(r),
    }, None


TRANSFORMS = {
    "street_sweeping": street_sweeping,
    "parking_meters": parking_meters,
    "meter_policies": meter_policies,
    "parking_regs": parking_regs,
}
