"""MySQL tables for city data + the ingest log.

Geometry columns are `GEOMETRY NOT NULL SRID 4326` with a SPATIAL INDEX.
They are always written with ST_GeomFromGeoJSON (longitude first), which avoids
MySQL 8's latitude-first axis order for SRID 4326 in WKT functions.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Engine


@dataclass(frozen=True)
class TableSpec:
    key: str            # dataset key in app.services.datasf.DATASETS
    table: str
    columns: tuple[str, ...]   # insert order; must match transform output keys
    geom_column: str
    ddl: str


SWEEPING = TableSpec(
    key="street_sweeping",
    table="city_street_sweeping",
    columns=("block_sweep_id", "cnn", "corridor", "limits", "block_side", "cnn_side", "schedule_label", "weekday_raw", "weekday_num",
             "from_hour", "to_hour", "week1", "week2", "week3", "week4", "week5", "holidays", "geom", "raw"),
    geom_column="geom",
    ddl="""
CREATE TABLE IF NOT EXISTS city_street_sweeping (
  id             BIGINT AUTO_INCREMENT PRIMARY KEY,
  block_sweep_id VARCHAR(20),
  cnn            VARCHAR(20) NOT NULL,
  corridor       VARCHAR(120),
  limits         VARCHAR(200),
  block_side     VARCHAR(20),
  cnn_side       CHAR(1)            COMMENT 'L or R side of the centerline',
  schedule_label VARCHAR(40)        COMMENT 'DataSF fullname, e.g. Wed 2nd and 4th',
  weekday_raw    VARCHAR(12),
  weekday_num    TINYINT NULL       COMMENT 'Mon=0..Sun=6; NULL e.g. for Holiday',
  from_hour      TINYINT NOT NULL,
  to_hour        TINYINT NOT NULL,
  week1 TINYINT(1) NOT NULL DEFAULT 0,
  week2 TINYINT(1) NOT NULL DEFAULT 0,
  week3 TINYINT(1) NOT NULL DEFAULT 0,
  week4 TINYINT(1) NOT NULL DEFAULT 0,
  week5 TINYINT(1) NOT NULL DEFAULT 0,
  holidays       TINYINT(1) NOT NULL DEFAULT 0 COMMENT '1 = also swept on holidays',
  geom           GEOMETRY NOT NULL SRID 4326,
  raw            JSON,
  loaded_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_cnn (cnn),
  KEY idx_weekday (weekday_num),
  SPATIAL INDEX sp_geom (geom)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
)

METERS = TableSpec(
    key="parking_meters",
    table="city_parking_meters",
    columns=("post_id", "street_name", "street_num", "blockface_id", "street_seg_ctrln_id", "cap_color",
             "active_meter_flag", "meter_type", "pay_station_id", "jurisdiction", "on_offstreet_type", "neighborhood",
             "location", "raw"),
    geom_column="location",
    ddl="""
CREATE TABLE IF NOT EXISTS city_parking_meters (
  id                  BIGINT AUTO_INCREMENT PRIMARY KEY,
  post_id             VARCHAR(20) NOT NULL,
  street_name         VARCHAR(80),
  street_num          VARCHAR(20),
  blockface_id        VARCHAR(20),
  street_seg_ctrln_id VARCHAR(20),
  cap_color           VARCHAR(20),
  active_meter_flag   VARCHAR(4)  COMMENT 'M or T = active',
  meter_type          VARCHAR(10) COMMENT 'SS single-space, MS multi-space',
  pay_station_id      VARCHAR(20) COMMENT 'multi-space pay station, NULL for SS',
  jurisdiction        VARCHAR(10) COMMENT 'SFMTA or PORT',
  on_offstreet_type   VARCHAR(10),
  neighborhood        VARCHAR(80),
  location            POINT NOT NULL SRID 4326,
  raw                 JSON,
  loaded_at           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_post (post_id),
  SPATIAL INDEX sp_location (location)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
)

POLICIES = TableSpec(
    key="meter_policies",
    table="city_meter_policies",
    columns=("post_id", "parking_space_id", "day_raw", "day_num", "start_min", "end_min", "schedule_type",
             "hourly_rate", "time_limit_minutes", "start_date", "end_date"),
    geom_column="",
    ddl="""
CREATE TABLE IF NOT EXISTS city_meter_policies (
  id                 BIGINT AUTO_INCREMENT PRIMARY KEY,
  post_id            VARCHAR(20) NOT NULL,
  parking_space_id   VARCHAR(20),
  day_raw            VARCHAR(12),
  day_num            TINYINT NOT NULL      COMMENT 'Mon=0..Sun=6',
  start_min          SMALLINT NOT NULL     COMMENT 'minutes after midnight',
  end_min            SMALLINT NOT NULL,
  schedule_type      VARCHAR(12)           COMMENT 'e.g. OP, PRE, FREE, TOW',
  hourly_rate        DECIMAL(6,2) NULL,
  time_limit_minutes INT NULL,
  start_date         DATE NULL,
  end_date           DATE NULL,
  loaded_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_post_day (post_id, day_num, start_min)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
)

REGULATIONS = TableSpec(
    key="parking_regs",
    table="city_parking_regulations",
    columns=("objectid", "regulation", "reg_details", "agency", "days", "hours_raw", "begin_min", "end_min",
             "hr_limit", "length_ft", "rpp_area1", "rpp_area2", "rpp_area3", "exceptions", "from_time", "to_time", "neighborhood", "geom", "raw"),
    geom_column="geom",
    ddl="""
CREATE TABLE IF NOT EXISTS city_parking_regulations (
  id           BIGINT AUTO_INCREMENT PRIMARY KEY,
  objectid     INT,
  regulation   VARCHAR(80) NOT NULL,
  reg_details  VARCHAR(500),
  agency       VARCHAR(80)  COMMENT 'agency allowed to park with a Government permit',
  days         VARCHAR(30),
  hours_raw    VARCHAR(30),
  begin_min    SMALLINT NULL,
  end_min      SMALLINT NULL,
  hr_limit     DECIMAL(5,2) NULL,
  length_ft    INT NULL     COMMENT 'blockface length; /20 ~ number of car spaces',
  rpp_area1    VARCHAR(10),
  rpp_area2    VARCHAR(10),
  rpp_area3    VARCHAR(10),
  exceptions   VARCHAR(500),
  from_time    VARCHAR(20),
  to_time      VARCHAR(20),
  neighborhood VARCHAR(80),
  geom         GEOMETRY NOT NULL SRID 4326,
  raw          JSON,
  loaded_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_regulation (regulation),
  SPATIAL INDEX sp_geom (geom)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
)

INGEST_RUNS_DDL = """
CREATE TABLE IF NOT EXISTS ingest_runs (
  id            BIGINT AUTO_INCREMENT PRIMARY KEY,
  dataset       VARCHAR(40) NOT NULL,
  source        VARCHAR(20) NOT NULL DEFAULT 'api',
  status        ENUM('running','success','failed') NOT NULL,
  started_at    DATETIME NOT NULL,
  finished_at   DATETIME NULL,
  rows_fetched  INT NOT NULL DEFAULT 0,
  rows_loaded   INT NOT NULL DEFAULT 0,
  rows_skipped  INT NOT NULL DEFAULT 0,
  skip_reasons  JSON,
  previous_rows INT NULL,
  error         TEXT,
  KEY idx_dataset_started (dataset, started_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

SPECS: dict[str, TableSpec] = {s.key: s for s in (SWEEPING, METERS, POLICIES, REGULATIONS)}


def _existing_columns(conn, table: str) -> set[str]:
    rows = conn.execute(
        text("SELECT column_name FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = :t"),
        {"t": table},
    ).scalars()
    return {r.lower() for r in rows}


def ensure_schema(engine: Engine) -> None:
    """Create missing tables. If a city_* table exists but lacks columns we now store,
    drop and recreate it: city tables hold only re-downloadable DataSF data, and the
    next import refills them."""
    with engine.begin() as conn:
        for spec in SPECS.values():
            existing = _existing_columns(conn, spec.table)
            if existing and existing - {"id", "loaded_at"} != set(spec.columns):
                conn.execute(text(f"DROP TABLE {spec.table}"))
            conn.execute(text(spec.ddl))
        conn.execute(text(INGEST_RUNS_DDL))
