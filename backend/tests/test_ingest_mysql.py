"""Integration test: full import into a real MySQL 8, using fixture rows (no DataSF needed).

Uses a SEPARATE database so your real data is never touched:
    TEST_DATABASE_URL (default: DATABASE_URL with the db name + "_test", e.g. parking_test)
Create it once (docker-compose does this for you via docker/mysql-init.sql):
    CREATE DATABASE parking_test; GRANT ALL ON parking_test.* TO 'parking'@'%';
Run:
    pytest -m mysql -v
"""
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.config import get_settings
from app.ingest import loader
from app.ingest.schema import SPECS, ensure_schema

pytestmark = pytest.mark.mysql
ROWS = json.loads((Path(__file__).parent / "fixtures" / "datasf_rows.json").read_text())


def _test_url() -> str:
    if os.getenv("TEST_DATABASE_URL"):
        return os.environ["TEST_DATABASE_URL"]
    url = make_url(get_settings().database_url)
    return url.set(database=f"{url.database}_test").render_as_string(hide_password=False)


@pytest.fixture(scope="module")
def engine():
    eng = create_engine(_test_url(), pool_pre_ping=True)
    try:
        with eng.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"test database not reachable: {exc}")
    with eng.begin() as c:
        for s in SPECS.values():
            c.execute(text(f"DROP TABLE IF EXISTS {s.table}, {s.table}_new, {s.table}_old"))
        c.execute(text("DROP TABLE IF EXISTS ingest_runs"))
    ensure_schema(eng)
    yield eng
    eng.dispose()


def fixture_fetcher(key):
    return [ROWS[key]]  # one page


def test_full_ingest_loads_good_rows_and_skips_bad(engine):
    results = {r["dataset"]: r for r in loader.run_ingest(engine, fetcher=fixture_fetcher, source="test")}

    assert results["street_sweeping"]["status"] == "success"
    assert results["street_sweeping"]["rows_loaded"] == 2
    assert results["street_sweeping"]["skip_reasons"] == {"no_geometry": 1, "outside_sf_or_swapped": 1}
    assert results["parking_meters"]["rows_loaded"] == 2
    assert results["parking_regs"]["rows_loaded"] == 2
    assert results["meter_policies"]["rows_loaded"] == 3   # expired row skipped (real date.today() is >= 2026-11-23)

    with engine.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM ingest_runs WHERE status='success'")).scalar() == 4
        # no leftover staging tables
        left = c.execute(text("SHOW TABLES LIKE 'city\\_%\\_new'")).fetchall()
        assert left == []


def test_geometry_is_lon_lat_and_spatially_queryable(engine):
    """A point on 1st St (lng -122.3989, lat 37.7908) must be within 30 m of the 1st St sweeping segment."""
    point = json.dumps({"type": "Point", "coordinates": [-122.39887, 37.79079]})
    with engine.connect() as c:
        lng, lat = c.execute(text("SELECT ST_Longitude(location), ST_Latitude(location) FROM city_parking_meters "
                                  "WHERE post_id='354-21160'")).one()
        assert round(lng, 4) == -122.4385 and round(lat, 4) == 37.8006

        near = c.execute(text("""
            SELECT cnn, ROUND(ST_Distance(geom, ST_GeomFromGeoJSON(:p))) AS meters
            FROM city_street_sweeping
            WHERE ST_Distance(geom, ST_GeomFromGeoJSON(:p)) < 30
        """), {"p": point}).all()
        assert [r.cnn for r in near] == ["100000"]

        meters = c.execute(text("""
            SELECT post_id, ROUND(ST_Distance_Sphere(location, ST_GeomFromGeoJSON(:p))) AS d
            FROM city_parking_meters ORDER BY d LIMIT 1
        """), {"p": point}).one()
        assert meters.post_id == "215-15390"   # Mission meter is closer to 1st St than the Marina one


def test_rerun_replaces_rows_instead_of_duplicating(engine):
    loader.run_ingest(engine, ["parking_regs"], fetcher=fixture_fetcher, source="test")
    with engine.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM city_parking_regulations")).scalar() == 2


def test_suspiciously_small_import_keeps_live_table(engine, monkeypatch):
    """If DataSF returns far fewer rows than we have, keep yesterday's data."""
    monkeypatch.setattr(loader, "MIN_RATIO", 0.9)   # 1 new row vs 2 live = 50% < 90%
    one_row = lambda key: [ROWS[key][:1]]  # noqa: E731
    res = loader.run_ingest(engine, ["parking_regs"], fetcher=one_row, source="test")[0]
    assert res["status"] == "failed" and "keeping the current table" in res["error"]
    with engine.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM city_parking_regulations")).scalar() == 2
        assert c.execute(text("SHOW TABLES LIKE 'city_parking_regulations_new'")).fetchall() == []


def test_fetch_error_is_recorded_not_raised(engine):
    def broken(key):
        raise ConnectionError("data.sf.gov unreachable")

    res = loader.run_ingest(engine, ["parking_meters"], fetcher=broken)[0]
    assert res["status"] == "failed"


def test_status_reports_live_rows(engine):
    st = loader.ingest_status(engine)
    assert st["street_sweeping"]["live_rows"] == 2
    assert st["parking_regs"]["last_run"]["status"] == "failed"   # the small-import test above
    assert st["parking_regs"]["last_success_at"] is not None


def test_old_table_layout_is_rebuilt(engine):
    """A city table from an older version (missing new columns) is dropped and recreated."""
    with engine.begin() as c:
        c.execute(text("DROP TABLE city_parking_regulations"))
        c.execute(text("CREATE TABLE city_parking_regulations (id BIGINT PRIMARY KEY, regulation VARCHAR(80))"))
    ensure_schema(engine)
    with engine.connect() as c:
        cols = {r[0] for r in c.execute(text("SHOW COLUMNS FROM city_parking_regulations"))}
    assert {"length_ft", "reg_details", "hours_raw", "geom"} <= cols
