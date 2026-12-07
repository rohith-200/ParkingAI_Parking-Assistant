"""Find the curb a driver is standing at, and every city rule that applies to it.

Steps (all from MySQL city_* tables, no network):
1. Street sweeping segments within 40 m -> nearest street centerline (cnn).
2. Which SIDE of that street the point is on: offset direction from the centerline,
   matched to DataSF `blockside` (North, SouthWest...), falling back to `cnnrightleft` (L/R
   relative to the direction the line is drawn - checked on Lombard St: R = North for a
   westbound-drawn line).
3. Sweeping rows for that cnn + side.
4. Regulation blockfaces within 25 m (nearest ones).
5. Nearest active meter on the same side within 20 m, plus its schedules (meter policies).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import text
from sqlalchemy.engine import Engine

SWEEP_RADIUS_M = 40
REG_RADIUS_M = 25
METER_RADIUS_M = 20
CENTERLINE_AMBIGUOUS_M = 3      # closer than this to the centerline -> can't tell the side
CAR_METER_CAPS = ("Grey", "Green", "Yellow", "Red")

CARDINAL = {"north": 0, "northeast": 45, "east": 90, "southeast": 135,
            "south": 180, "southwest": 225, "west": 270, "northwest": 315}


# ------------------------------------------------------------------ data
@dataclass
class SweepRow:
    cnn: str
    corridor: str | None
    limits: str | None
    block_side: str | None
    cnn_side: str | None
    schedule_label: str | None
    weekday_raw: str | None
    weekday_num: int | None
    from_hour: int
    to_hour: int
    weeks: tuple[int, int, int, int, int]
    holidays: int


@dataclass
class RegRow:
    id: int
    regulation: str
    reg_details: str | None
    agency: str | None
    days: str | None
    hours_raw: str | None
    begin_min: int | None
    end_min: int | None
    hr_limit: float | None
    rpp_areas: tuple[str, ...]
    exceptions: str | None
    distance_m: float


@dataclass
class PolicyRow:
    day_num: int
    start_min: int
    end_min: int
    schedule_type: str
    hourly_rate: float | None
    time_limit_minutes: int | None
    start_date: date | None
    end_date: date | None


@dataclass
class Meter:
    post_id: str
    street_name: str | None
    street_num: str | None
    cap_color: str | None
    active_meter_flag: str | None
    meter_type: str | None
    pay_station_id: str | None
    jurisdiction: str | None
    distance_m: float
    policies: list[PolicyRow] = field(default_factory=list)


@dataclass
class CurbContext:
    lat: float
    lng: float
    street: str | None = None              # "Lombard St (Webster St - Fillmore St), North side"
    corridor: str | None = None
    side: str | None = None                # blockside of the matched rows, e.g. "North"
    side_confident: bool = False
    distance_to_street_m: float | None = None
    other_street_close: bool = False       # near an intersection: another street almost as close
    per_side_lines: bool = False           # DataSF drew a separate line along each curb of this block
    sweeping: list[SweepRow] = field(default_factory=list)
    regulations: list[RegRow] = field(default_factory=list)
    meter: Meter | None = None
    nearby_meter_caps: list[str] = field(default_factory=list)
    lane_meter_ids: list[str] = field(default_factory=list)   # meters on the driver's side of the block, nearest first

    @property
    def matched(self) -> bool:
        return self.street is not None


# ------------------------------------------------------------------ geometry (pure, unit-tested)
def _to_xy(lng: float, lat: float, lat0: float, lng0: float) -> tuple[float, float]:
    """Local equirectangular projection in meters around (lat0, lng0). Fine for < 1 km."""
    return ((lng - lng0) * 111_320 * math.cos(math.radians(lat0)), (lat - lat0) * 110_540)


def side_of_line(lat: float, lng: float, line: list[list[float]]) -> tuple[float, str, float]:
    """For a point and a GeoJSON LineString (lon, lat pairs) return
    (bearing from the line to the point in degrees 0=N 90=E, 'L' or 'R' relative to the
    line's drawing direction, distance in meters)."""
    pts = [_to_xy(p[0], p[1], lat, lng) for p in line]
    best = None
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        dx, dy = x2 - x1, y2 - y1
        seg2 = dx * dx + dy * dy or 1e-9
        t = max(0.0, min(1.0, ((0 - x1) * dx + (0 - y1) * dy) / seg2))
        qx, qy = x1 + t * dx, y1 + t * dy
        d = math.hypot(qx, qy)
        if best is None or d < best[0]:
            best = (d, qx, qy, dx, dy)
    d, qx, qy, dx, dy = best
    vx, vy = -qx, -qy                                   # from nearest point on line to the user
    bearing = (math.degrees(math.atan2(vx, vy)) + 360) % 360
    cross = dx * vy - dy * vx
    return bearing, ("L" if cross > 0 else "R"), d


def side_matches(block_side: str | None, cnn_side: str | None, bearing: float, lr: str) -> bool:
    if block_side and block_side.strip().lower() in CARDINAL:
        diff = abs((CARDINAL[block_side.strip().lower()] - bearing + 180) % 360 - 180)
        return diff <= 67.5
    return (cnn_side or "").upper()[:1] == lr


def _flatten(geojson: str) -> list[list[float]]:
    g = json.loads(geojson)
    return g["coordinates"] if g["type"] == "LineString" else [p for part in g["coordinates"] for p in part]


def _box(lat: float, lng: float, meters: float) -> str:
    dlat = meters / 110_540
    dlng = meters / (111_320 * math.cos(math.radians(lat)))
    ring = [[lng - dlng, lat - dlat], [lng + dlng, lat - dlat], [lng + dlng, lat + dlat],
            [lng - dlng, lat + dlat], [lng - dlng, lat - dlat]]
    return json.dumps({"type": "Polygon", "coordinates": [ring]})


def _point(lat: float, lng: float) -> str:
    return json.dumps({"type": "Point", "coordinates": [lng, lat]})


# ------------------------------------------------------------------ main lookup
def lookup(engine: Engine, lat: float, lng: float, side_hint: str | None = None,
           on_date: date | None = None, meter_radius_m: float = METER_RADIUS_M) -> CurbContext:
    ctx = CurbContext(lat=lat, lng=lng)
    p = {"p": _point(lat, lng)}
    with engine.connect() as c:
        # 1-3 street sweeping -------------------------------------------------
        rows = c.execute(text(f"""
            SELECT cnn, corridor, limits, block_side, cnn_side, schedule_label, weekday_raw, weekday_num,
                   from_hour, to_hour, week1, week2, week3, week4, week5, holidays,
                   ST_AsGeoJSON(geom) AS g, ST_Distance(geom, ST_GeomFromGeoJSON(:p)) AS d
            FROM city_street_sweeping
            WHERE MBRIntersects(geom, ST_GeomFromGeoJSON(:box))
              AND ST_Distance(geom, ST_GeomFromGeoJSON(:p)) <= {SWEEP_RADIUS_M}
            ORDER BY d"""), {**p, "box": _box(lat, lng, SWEEP_RADIUS_M)}).mappings().all()

        line = None
        if rows:
            nearest = rows[0]
            ctx.corridor = nearest["corridor"]
            ctx.distance_to_street_m = round(float(nearest["d"]), 1)
            other = [r for r in rows if r["corridor"] != nearest["corridor"]]
            ctx.other_street_close = bool(other) and float(other[0]["d"]) - float(nearest["d"]) < 5
            line = _flatten(nearest["g"])
            bearing, lr, dist = side_of_line(lat, lng, line)
            # Same block = same corridor + limits. NOT same cnn: in real DataSF data the two sides of a
            # block have different cnn values (Lombard: 8459201 north, 8459101 south).
            same_cnn = [r for r in rows if r["corridor"] == nearest["corridor"] and r["limits"] == nearest["limits"]]
            # Two ways DataSF draws a block:
            #  a) one line per side, along each curb (Lombard: lines ~14 m apart) -> nearest line = your side
            #  b) both sides on one centerline -> decide the side from which way the point is offset
            by_line: dict[str, list] = {}
            for r in same_cnn:
                by_line.setdefault(r["g"], []).append(r)
            per_side_lines = len(by_line) > 1
            ctx.per_side_lines = per_side_lines

            if side_hint:
                h = side_hint.strip().lower()
                chosen = [r for r in same_cnn if (r["block_side"] or "").lower() == h
                          or (r["cnn_side"] or "").lower() == h[:1]]
                ctx.side_confident = bool(chosen)
            elif per_side_lines:
                ranked = sorted(by_line.values(), key=lambda grp: float(grp[0]["d"]))
                gap = float(ranked[1][0]["d"]) - float(ranked[0][0]["d"])
                chosen = ranked[0] if gap >= 2 else ranked[0] + ranked[1]   # < 2 m apart: can't tell
                ctx.side_confident = gap >= 2
            elif dist < CENTERLINE_AMBIGUOUS_M:
                chosen, ctx.side_confident = same_cnn, False
            else:
                chosen = [r for r in same_cnn if side_matches(r["block_side"], r["cnn_side"], bearing, lr)]
                ctx.side_confident = bool(chosen)
            if not chosen:              # couldn't decide: keep both sides, flagged as unsure
                chosen = same_cnn
            side_lines = [_flatten(g) for g in by_line] if per_side_lines else []
            chosen_line = _flatten(chosen[0]["g"])

            sides = sorted({r["block_side"] or r["cnn_side"] or "?" for r in chosen})
            ctx.side = sides[0] if len(sides) == 1 else None
            limits = " ".join((nearest["limits"] or "").split())       # DataSF uses double spaces: "A St  -  B St"
            ctx.street = f"{nearest['corridor']} ({limits})" + (f", {ctx.side} side" if ctx.side else "")
            seen = set()
            for r in chosen:
                key = (r["block_side"], r["weekday_raw"], r["from_hour"], r["to_hour"],
                       r["week1"], r["week2"], r["week3"], r["week4"], r["week5"], r["holidays"])
                if key in seen:     # DataSF has exact duplicate schedule rows
                    continue
                seen.add(key)
                ctx.sweeping.append(SweepRow(
                    cnn=r["cnn"], corridor=r["corridor"], limits=r["limits"], block_side=r["block_side"],
                    cnn_side=r["cnn_side"], schedule_label=r["schedule_label"], weekday_raw=r["weekday_raw"],
                    weekday_num=r["weekday_num"], from_hour=int(r["from_hour"]), to_hour=int(r["to_hour"]),
                    weeks=(r["week1"], r["week2"], r["week3"], r["week4"], r["week5"]), holidays=r["holidays"]))

        # 4 regulations -------------------------------------------------------
        regs = c.execute(text(f"""
            SELECT id, regulation, reg_details, agency, days, hours_raw, begin_min, end_min, hr_limit,
                   rpp_area1, rpp_area2, rpp_area3, exceptions,
                   ST_Distance(geom, ST_GeomFromGeoJSON(:p)) AS d
            FROM city_parking_regulations
            WHERE MBRIntersects(geom, ST_GeomFromGeoJSON(:box))
              AND ST_Distance(geom, ST_GeomFromGeoJSON(:p)) <= {REG_RADIUS_M}
            ORDER BY d"""), {**p, "box": _box(lat, lng, REG_RADIUS_M)}).mappings().all()
        if regs:
            cutoff = float(regs[0]["d"]) + 4
            for r in regs:
                if float(r["d"]) > cutoff:
                    break
                ctx.regulations.append(RegRow(
                    id=r["id"], regulation=r["regulation"], reg_details=r["reg_details"], agency=r["agency"],
                    days=r["days"], hours_raw=r["hours_raw"], begin_min=r["begin_min"], end_min=r["end_min"],
                    hr_limit=float(r["hr_limit"]) if r["hr_limit"] is not None else None,
                    rpp_areas=tuple(a for a in (r["rpp_area1"], r["rpp_area2"], r["rpp_area3"]) if a),
                    exceptions=r["exceptions"], distance_m=round(float(r["d"]), 1)))

        # 5 meters ------------------------------------------------------------
        meters = c.execute(text(f"""
            SELECT post_id, street_name, street_num, cap_color, active_meter_flag, meter_type, pay_station_id,
                   jurisdiction, ST_Latitude(location) AS lat, ST_Longitude(location) AS lng,
                   ST_Distance_Sphere(location, ST_GeomFromGeoJSON(:p)) AS d
            FROM city_parking_meters
            WHERE MBRIntersects(location, ST_GeomFromGeoJSON(:box))
              AND active_meter_flag IN ('M', 'P', 'T')
              AND on_offstreet_type = 'ON'
              AND ST_Distance_Sphere(location, ST_GeomFromGeoJSON(:p)) <= {float(meter_radius_m)}
            ORDER BY d"""), {**p, "box": _box(lat, lng, meter_radius_m)}).mappings().all()
        if meters and line is not None and ctx.side_confident:
            # keep meters on the same side of the street as the driver
            same_side = []
            if ctx.per_side_lines:
                # a meter belongs to the side whose curb line it is closest to
                for m in meters:
                    mlat, mlng = float(m["lat"]), float(m["lng"])
                    dists = [side_of_line(mlat, mlng, sl)[2] for sl in side_lines]
                    if side_of_line(mlat, mlng, chosen_line)[2] <= min(dists) + 0.01:
                        same_side.append(m)
            else:
                user_bearing, _, _ = side_of_line(lat, lng, line)
                for m in meters:
                    b, _, _ = side_of_line(float(m["lat"]), float(m["lng"]), line)
                    if abs((b - user_bearing + 180) % 360 - 180) <= 90:
                        same_side.append(m)
            meters = same_side
        ctx.nearby_meter_caps = sorted({m["cap_color"] for m in meters if m["cap_color"]})
        ctx.lane_meter_ids = [m["post_id"] for m in meters]
        car_meters = [m for m in meters if m["cap_color"] in CAR_METER_CAPS] or meters
        if car_meters:
            m = car_meters[0]
            today = on_date or date.today()
            pol = c.execute(text("""
                SELECT day_num, start_min, end_min, schedule_type, hourly_rate, time_limit_minutes, start_date, end_date
                FROM city_meter_policies
                WHERE post_id = :pid AND (end_date IS NULL OR end_date >= :today)
                ORDER BY day_num, start_min"""), {"pid": m["post_id"], "today": today}).mappings().all()
            ctx.meter = Meter(
                post_id=m["post_id"], street_name=m["street_name"], street_num=m["street_num"],
                cap_color=m["cap_color"], active_meter_flag=m["active_meter_flag"], meter_type=m["meter_type"],
                pay_station_id=m["pay_station_id"], jurisdiction=m["jurisdiction"],
                distance_m=round(float(m["d"]), 1),
                policies=[PolicyRow(day_num=r["day_num"], start_min=r["start_min"], end_min=r["end_min"],
                                    schedule_type=r["schedule_type"],
                                    hourly_rate=float(r["hourly_rate"]) if r["hourly_rate"] is not None else None,
                                    time_limit_minutes=r["time_limit_minutes"], start_date=r["start_date"],
                                    end_date=r["end_date"]) for r in pol])
    return ctx
