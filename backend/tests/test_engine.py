"""Rules engine scenarios (offline, no DB).

Street sweeping rows are REAL DataSF rows for Lombard St, Webster St - Fillmore St (cnn 8459201 north side,
8459101 south side), fetched Nov 26, 2026. The north side matches the sign in test1.jpeg:
"NO PARKING 6 AM TO 8 AM TUES AND THURS STREET SWEEPING".
"""
from datetime import date, datetime

import pytest

from app.rules import calendar as cal
from app.rules.calendar import SF_TZ
from app.rules.context import CurbContext, Meter, PolicyRow, RegRow, SweepRow, side_matches, side_of_line
from app.rules.engine import DriverOptions, VisionHints, evaluate


def T(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=SF_TZ)


def sweep(day_num, raw, frm, to, weeks, side="North", lr="R", holidays=0):
    return SweepRow(cnn="8459201", corridor="Lombard St", limits="Webster St - Fillmore St", block_side=side,
                    cnn_side=lr, schedule_label=raw, weekday_raw=raw, weekday_num=day_num, from_hour=frm,
                    to_hour=to, weeks=weeks, holidays=holidays)


LOMBARD_NORTH = [
    sweep(1, "Tues", 6, 8, (1, 0, 1, 0, 0)),
    sweep(1, "Tues", 6, 8, (0, 1, 0, 1, 0)),
    sweep(3, "Thu", 6, 8, (1, 0, 1, 0, 0)),
]


def lombard(**kw) -> CurbContext:
    base = dict(lat=37.80004, lng=-122.4352, street="Lombard St (Webster St - Fillmore St), North side",
                corridor="Lombard St", side="North", side_confident=True, distance_to_street_m=10.0,
                sweeping=list(LOMBARD_NORTH))
    base.update(kw)
    return CurbContext(**base)


def meter(policies, cap="Grey", flag="M", jurisdiction="SFMTA"):
    return Meter(post_id="X-1", street_name="LOMBARD ST", street_num="2100", cap_color=cap, active_meter_flag=flag,
                 meter_type="SS", pay_station_id=None, jurisdiction=jurisdiction, distance_m=4.0, policies=policies)


def weekday_policies(start=540, end=1080, rate=3.0, limit=120, days=range(0, 6)):
    out = []
    for d in days:
        out += [PolicyRow(d, 0, start, "FREE", None, None, None, None),
                PolicyRow(d, start, end, "OP", rate, limit, None, None),
                PolicyRow(d, end, 1440, "FREE", None, None, None, None)]
    return out


# ------------------------------------------------------------------ calendar
def test_holidays_match_sfmta_2026_table():
    h = cal.sfmta_holidays(2026)
    assert h[date(2026, 11, 26)] == ("Thanksgiving Day", cal.FULL)
    assert h[date(2026, 11, 27)] == ("Day After Thanksgiving", cal.PARTIAL)
    assert h[date(2026, 7, 3)][0] == "Independence Day"        # July 4 is a Saturday -> observed Friday
    assert len(h) == 12


@pytest.mark.parametrize("txt, days", [("M-F", {0, 1, 2, 3, 4}), ("M-Sa", {0, 1, 2, 3, 4, 5}), ("M-S", {0, 1, 2, 3, 4, 5}),
                                       ("M-Su", set(range(7))), ("M, TH", {0, 3}), ("m-f", {0, 1, 2, 3, 4}),
                                       ("Sa", {5}), (None, None), ("", None)])
def test_parse_days(txt, days):
    assert cal.parse_days(txt) == days


def test_when_text():
    now = T(2026, 11, 24, 16, 30)
    assert cal.when_text(T(2026, 11, 24, 18), now) == "6:00 PM today"
    assert cal.when_text(T(2026, 11, 25, 6), now) == "6:00 AM tomorrow (Wed)"
    assert cal.when_text(T(2026, 11, 28, 8), now) == "8:00 AM Sat (Nov 28)"


# ------------------------------------------------------------------ side of street (real Lombard geometry)
LOMBARD_LINE = [[-122.43440469859, 37.800051548758], [-122.43604617343, 37.799842952496]]   # drawn westbound


def test_side_of_street_on_real_lombard_line():
    b_north, lr_north, d_north = side_of_line(37.80004, -122.4352, LOMBARD_LINE)
    b_south, lr_south, _ = side_of_line(37.79986, -122.4352, LOMBARD_LINE)
    assert side_matches("North", "R", b_north, lr_north) and not side_matches("South", "L", b_north, lr_north)
    assert side_matches("South", "L", b_south, lr_south)
    assert lr_north == "R" and lr_south == "L"          # DataSF cnnrightleft agrees with drawing direction
    assert 5 < d_north < 15


# ------------------------------------------------------------------ street sweeping
def test_during_sweeping_is_illegal_until_it_ends():
    f = evaluate(lombard(), T(2026, 12, 1, 7, 0))       # Tue Dec 1 = 1st Tuesday
    assert f.verdict == "illegal"
    assert f.can_park_from_text == "8:00 AM today"
    assert any("Street sweeping Tue 6:00-8:00 AM" in r for r in f.reasons)
    assert f.leave_by_text is None


def test_before_sweeping_must_leave_by_6am():
    f = evaluate(lombard(), T(2026, 12, 1, 5, 0))
    assert f.verdict == "legal_with_limits"
    assert f.leave_by_text == "6:00 AM today"


def test_evening_before_sweeping():
    f = evaluate(lombard(), T(2026, 11, 30, 16, 30))     # Mon -> sweeping Tue 6 AM
    assert f.leave_by_text == "6:00 AM tomorrow (Tue)"


def test_thursday_week_two_has_no_row_in_fixture():
    f = evaluate(lombard(), T(2026, 12, 10, 7, 0))       # 2nd Thursday: only weeks 1 & 3 in our rows
    assert f.verdict != "illegal"


def test_thanksgiving_daytime_sweeping_not_enforced():
    ctx = lombard(sweeping=[sweep(3, "Thu", 6, 8, (0, 0, 0, 1, 0))])     # 4th Thursday = Nov 26
    assert evaluate(ctx, T(2026, 11, 26, 7, 0)).verdict != "illegal"
    assert "Thanksgiving" in (evaluate(ctx, T(2026, 11, 26, 7, 0)).holiday_text or "")


def test_day_after_thanksgiving_night_sweeping_enforced_daytime_not():
    ctx = lombard(sweeping=[sweep(4, "Fri", 2, 4, (1, 1, 1, 1, 1)), sweep(4, "Fri", 9, 11, (1, 1, 1, 1, 1))])
    assert evaluate(ctx, T(2026, 11, 27, 3, 0)).verdict == "illegal"
    assert evaluate(ctx, T(2026, 11, 27, 10, 0)).verdict != "illegal"


# ------------------------------------------------------------------ meters
def test_the_smoke_test_scenario_leave_by_sweeping_not_time_limit():
    """Tue 4:30 PM, meter 9-6 $3/hr 2h limit, sweeping Wed 6-8: pay until 6 PM, stay overnight, move by 6 AM."""
    ctx = lombard(sweeping=[sweep(2, "Wed", 6, 8, (1, 1, 1, 1, 1))], meter=meter(weekday_policies()))
    f = evaluate(ctx, T(2026, 11, 24, 16, 30))
    assert f.verdict == "legal_with_limits"
    assert f.pay_required_now and f.hourly_rate_text == "$3.00/hr"
    assert f.pay_until_text == "6:00 PM today"
    assert f.leave_by_text == "6:00 AM tomorrow (Wed)"
    assert f.estimated_cost_text == "$4.50 if you stay until 6:00 PM today"


def test_time_limit_binds_in_the_morning():
    ctx = lombard(sweeping=[], meter=meter(weekday_policies(start=420, rate=4.0, limit=60)))
    f = evaluate(ctx, T(2026, 11, 24, 10, 0))
    assert f.leave_by_text == "11:00 AM today" and f.estimated_cost_text == "$4.00 if you stay until 11:00 AM today"


def test_adjacent_meter_buckets_are_merged_for_the_limit():
    pol = [PolicyRow(1, 540, 720, "OP", 3.0, 120, None, None), PolicyRow(1, 720, 900, "OP", 2.5, 120, None, None)]
    f = evaluate(lombard(sweeping=[], meter=meter(pol)), T(2026, 11, 24, 11, 0))
    assert f.leave_by_text == "1:00 PM today"


def test_meters_off_on_thanksgiving():
    f = evaluate(lombard(sweeping=[], meter=meter(weekday_policies(days=range(7)))), T(2026, 11, 26, 10, 0))
    assert f.verdict == "legal" and not f.pay_required_now


def test_port_meters_enforced_on_thanksgiving():
    m = meter(weekday_policies(days=range(7)), jurisdiction="PORT")
    assert evaluate(lombard(sweeping=[], meter=m), T(2026, 11, 26, 10, 0)).pay_required_now


def test_yellow_cap_meter_commercial_only_during_hours():
    ctx = lombard(sweeping=[], meter=meter(weekday_policies(), cap="Yellow"))
    assert evaluate(ctx, T(2026, 11, 24, 10, 0)).verdict == "illegal"
    assert evaluate(ctx, T(2026, 11, 24, 19, 0)).verdict != "illegal"


def test_tow_away_bucket():
    pol = [PolicyRow(1, 420, 540, "TOW", None, None, None, None), PolicyRow(1, 540, 1080, "OP", 3.0, 120, None, None)]
    f = evaluate(lombard(sweeping=[], meter=meter(pol)), T(2026, 11, 24, 8, 0))
    assert f.verdict == "illegal" and f.can_park_from_text == "9:00 AM today"


def test_prepay_window_is_free_now():
    pol = [PolicyRow(1, 270, 420, "PRE", None, 60, None, None), PolicyRow(1, 420, 1080, "OP", 4.0, 60, None, None)]
    f = evaluate(lombard(sweeping=[], meter=meter(pol)), T(2026, 11, 24, 6, 0))
    assert not f.pay_required_now and f.pay_from_text == "7:00 AM today"


# ------------------------------------------------------------------ regulations
def reg(regulation, days="M-F", begin=540, end=1080, hr=2.0, rpp=("N",)):
    return RegRow(id=1, regulation=regulation, reg_details=None, agency=None, days=days, hours_raw=None,
                  begin_min=begin, end_min=end, hr_limit=hr, rpp_areas=rpp, exceptions=None, distance_m=8.0)


def test_time_limited_regulation_and_rpp_exemption():
    ctx = lombard(sweeping=[], regulations=[reg("Time limited")])
    assert evaluate(ctx, T(2026, 11, 24, 10, 0)).leave_by_text == "12:00 PM today"
    exempt = evaluate(ctx, T(2026, 11, 24, 10, 0), opts=DriverOptions(rpp_area="n"))
    assert exempt.leave_by_text is None and exempt.verdict == "legal"


def test_no_parking_any_time():
    ctx = lombard(sweeping=[], regulations=[reg("No parking any time", days=None, begin=None, end=None)])
    f = evaluate(ctx, T(2026, 11, 26, 10, 0))         # even on Thanksgiving (safety rule)
    assert f.verdict == "illegal" and f.can_park_from_text is None


# ------------------------------------------------------------------ photo hints
def test_red_curb_from_photo_is_illegal():
    v = VisionHints(curb_color="red", curb_painted=True, curb_confidence=0.9)
    assert evaluate(lombard(), T(2026, 11, 24, 12, 0), vision=v).verdict == "illegal"


def test_low_confidence_curb_only_warns():
    v = VisionHints(curb_color="red", curb_painted=True, curb_confidence=0.5)
    f = evaluate(lombard(), T(2026, 11, 24, 12, 0), vision=v)
    assert f.verdict != "illegal" and any("may be red" in w for w in f.warnings)


def test_photo_sign_matching_city_data_and_unknown_sign():
    v = VisionHints(curb_color="green", curb_painted=True, curb_confidence=1.0,
                    parking_signs=[("street_sweeping", "NO PARKING\n6 AM TO 8 AM\nTUES AND THURS\nSTREET SWEEPING"),
                                   ("no_stopping", "NO STOPPING")])
    f = evaluate(lombard(), T(2026, 11, 24, 12, 0), vision=v)
    assert any("matches city data" in r for r in f.reasons)
    assert any("NO STOPPING" in w for w in f.warnings)
    assert f.confidence == "medium" and f.verdict == "legal_with_limits"      # green curb -> limits


def test_unmatched_location_is_unsure():
    f = evaluate(CurbContext(lat=37.0, lng=-122.0), T(2026, 11, 24, 12, 0))
    assert f.verdict == "unsure" and f.confidence == "low"


def test_llm_payload_has_no_iso_timestamps():
    f = evaluate(lombard(), T(2026, 11, 30, 16, 30))
    payload = f.for_llm()
    assert "leave_by" not in payload and "checked_at" not in payload and "sources" not in payload
    assert payload["leave_by_text"] == "6:00 AM tomorrow (Tue)"



def test_sweeping_sign_mislabeled_by_vlm_still_confirms_city_data():
    """Real output for test1.jpeg on Nov 26: Gemma labeled the sweeping sign kind='no_parking'."""
    v = VisionHints(curb_color="green", curb_painted=True, curb_confidence=1.0,
                    parking_signs=[("no_parking", "NO PARKING\n6 AM TO 8 AM\nTUES AND THURS\nSTREET SWEEPING")])
    f = evaluate(lombard(), T(2026, 11, 26, 18, 28), vision=v)
    assert any("matches city data" in r for r in f.reasons)
    assert not any("doesn't list" in w for w in f.warnings)
    assert f.confidence == "high"
    assert f.leave_by_text == "6:00 AM Tue (Dec 1)"
    assert any("not enforced today (Thanksgiving Day)" in w for w in f.warnings)


def test_sweeping_sign_with_different_hours_is_flagged():
    v = VisionHints(parking_signs=[("street_sweeping", "NO PARKING 8 AM TO 10 AM TUESDAY STREET SWEEPING")])
    f = evaluate(lombard(), T(2026, 11, 24, 12, 0), vision=v)
    assert any("different hours" in w for w in f.warnings) and f.confidence == "medium"


@pytest.mark.parametrize("txt, hours", [("6 AM TO 8 AM", (6, 8)), ("12 MIDNIGHT TO 6 AM", (0, 6)),
                                        ("9AM-11AM", (9, 11)), ("10 PM TO 12 AM", (22, 24)), ("NO PARKING", None)])
def test_sign_hours(txt, hours):
    from app.rules.engine import _sign_hours
    assert _sign_hours(txt) == hours
