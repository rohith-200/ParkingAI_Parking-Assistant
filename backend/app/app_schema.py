"""App tables (not city data). Created at startup; see migrate() for the one-time v1 -> v2 change.

Times are naive DATETIME in San Francisco local time. Locations are stored as lat/lng columns
(for output) and as a POINT with a spatial index (for search).

v2 (Nov 27): one `parking_slots` table for street spots AND sellers' places, seller applications
approved by an admin, time-based bookings, driver profile + vehicle, payment method labels.
"""
from sqlalchemy import text
from sqlalchemy.engine import Engine

PARK_CHECKS_DDL = """
CREATE TABLE IF NOT EXISTS park_checks (
  id                 BIGINT AUTO_INCREMENT PRIMARY KEY,
  created_at         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  user_id            BIGINT NULL,
  lat                DOUBLE NOT NULL,
  lng                DOUBLE NOT NULL,
  checked_for        DATETIME NOT NULL,
  verdict            VARCHAR(20) NOT NULL,
  confidence         VARCHAR(10) NOT NULL,
  street             VARCHAR(200),
  facts              JSON NOT NULL,
  explanation        JSON NOT NULL,
  explanation_source VARCHAR(40) NOT NULL,
  llm_model          VARCHAR(100),
  photo_path         VARCHAR(255),
  vlm                JSON,
  vlm_model          VARCHAR(100),
  timings_ms         JSON,
  KEY idx_created (created_at),
  KEY idx_verdict (verdict)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

USERS_DDL = """
CREATE TABLE IF NOT EXISTS users (
  id            BIGINT AUTO_INCREMENT PRIMARY KEY,
  name          VARCHAR(100) NOT NULL,
  email         VARCHAR(255) NOT NULL,
  password_hash VARCHAR(100) NOT NULL,
  role          ENUM('driver','seller') NOT NULL DEFAULT 'driver' COMMENT 'unused since v2: seller = approved application',
  phone         VARCHAR(30),
  vehicle_make  VARCHAR(50),
  vehicle_model VARCHAR(50),
  vehicle_color VARCHAR(30),
  license_plate VARCHAR(15),
  created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_email (email)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

# columns added to an existing v1 users table (accounts are kept)
USER_NEW_COLUMNS = {
    "phone": "VARCHAR(30)", "vehicle_make": "VARCHAR(50)", "vehicle_model": "VARCHAR(50)",
    "vehicle_color": "VARCHAR(30)", "license_plate": "VARCHAR(15)",
}

PARKING_SLOTS_DDL = """
CREATE TABLE IF NOT EXISTS parking_slots (
  id                  BIGINT AUTO_INCREMENT PRIMARY KEY,
  type                ENUM('street_parking_slot','garage','private_parking') NOT NULL,
  owner_id            BIGINT NULL               COMMENT 'seller (garage / private_parking)',
  reporter_id         BIGINT NULL               COMMENT 'driver who uploaded (street_parking_slot)',
  application_id      BIGINT NULL,
  name                VARCHAR(150) NOT NULL,
  business_name       VARCHAR(150),
  business_type       VARCHAR(30)               COMMENT 'garage, hotel, motel, restaurant, mall, office, residential, other',
  business_type_other VARCHAR(60),
  phone               VARCHAR(30),
  email               VARCHAR(255),
  address             VARCHAR(255),
  description         VARCHAR(1000),
  rules_text          VARCHAR(2000)             COMMENT 'rules, regulations and parking instructions',
  lat                 DOUBLE NOT NULL,
  lng                 DOUBLE NOT NULL,
  location            POINT NOT NULL SRID 4326,
  total_slots         INT NOT NULL DEFAULT 1,
  price_per_hour      DECIMAL(7,2) NULL,
  price_per_day       DECIMAL(7,2) NULL,
  is_24h              TINYINT(1) NOT NULL DEFAULT 0,
  open_min            SMALLINT NULL,
  close_min           SMALLINT NULL             COMMENT 'may be < open_min for overnight hours',
  open_days           VARCHAR(20) NOT NULL DEFAULT '0,1,2,3,4,5,6' COMMENT 'Mon=0..Sun=6',
  is_open             TINYINT(1) NOT NULL DEFAULT 1 COMMENT 'seller open/closed switch',
  is_active           TINYINT(1) NOT NULL DEFAULT 1,
  cars_fit            INT NULL                  COMMENT 'street: how many cars fit',
  curb_color          VARCHAR(10) NULL          COMMENT 'main color (first regular space)',
  spot_colors         JSON NULL                 COMMENT 'street: color of each space, e.g. ["grey","blue"]',
  meter_seen          TINYINT(1) NULL,
  meter_post_id       VARCHAR(20) NULL          COMMENT 'street: DataSF meter post ID picked for the spot',
  meter               JSON NULL                 COMMENT 'street: meter rate/schedule at upload time',
  no_parking_zone     VARCHAR(10) NULL          COMMENT 'yes / no / not_sure',
  driveway            TINYINT(1) NULL,
  details_source      ENUM('user','ai','ai_edited') NULL,
  vlm                 JSON NULL,
  facts               JSON NULL,
  verdict             VARCHAR(20) NULL,
  status              ENUM('free','taken') NOT NULL DEFAULT 'free',
  confirmations       INT NOT NULL DEFAULT 0,
  last_seen_free_at   DATETIME NULL             COMMENT 'street: upload or latest "still free"',
  created_at          DATETIME NOT NULL,
  updated_at          DATETIME NOT NULL,
  KEY idx_type_active (type, is_active),
  KEY idx_owner (owner_id),
  KEY idx_street_seen (type, status, last_seen_free_at),
  SPATIAL INDEX sp_location (location)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

SLOT_PHOTOS_DDL = """
CREATE TABLE IF NOT EXISTS parking_slot_photos (
  id             BIGINT AUTO_INCREMENT PRIMARY KEY,
  slot_id        BIGINT NULL,
  application_id BIGINT NULL,
  path           VARCHAR(255) NOT NULL,
  sort_order     INT NOT NULL DEFAULT 0,
  created_at     DATETIME NOT NULL,
  KEY idx_slot (slot_id),
  KEY idx_application (application_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

SELLER_APPLICATIONS_DDL = """
CREATE TABLE IF NOT EXISTS seller_applications (
  id                  BIGINT AUTO_INCREMENT PRIMARY KEY,
  user_id             BIGINT NOT NULL,
  status              ENUM('pending','approved','rejected') NOT NULL DEFAULT 'pending',
  contact_name        VARCHAR(100) NOT NULL,
  phone               VARCHAR(30) NOT NULL,
  email               VARCHAR(255) NOT NULL,
  business_name       VARCHAR(150),
  business_type       VARCHAR(30) NOT NULL,
  business_type_other VARCHAR(60),
  address             VARCHAR(255) NOT NULL,
  lat                 DOUBLE NOT NULL,
  lng                 DOUBLE NOT NULL,
  total_slots         INT NOT NULL,
  description         VARCHAR(1000),
  rules_text          VARCHAR(2000),
  is_24h              TINYINT(1) NOT NULL DEFAULT 0,
  open_min            SMALLINT NULL,
  close_min           SMALLINT NULL,
  open_days           VARCHAR(20) NOT NULL DEFAULT '0,1,2,3,4,5,6',
  price_per_hour      DECIMAL(7,2) NOT NULL,
  price_per_day       DECIMAL(7,2) NULL,
  agreed              TINYINT(1) NOT NULL,
  review_note         VARCHAR(500),
  reviewed_by         BIGINT NULL,
  reviewed_at         DATETIME NULL,
  slot_id             BIGINT NULL               COMMENT 'parking_slots row created on approval',
  created_at          DATETIME NOT NULL,
  updated_at          DATETIME NOT NULL,
  KEY idx_user (user_id),
  KEY idx_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

BOOKINGS_DDL = """
CREATE TABLE IF NOT EXISTS bookings (
  id             BIGINT AUTO_INCREMENT PRIMARY KEY,
  slot_id        BIGINT NOT NULL,
  driver_id      BIGINT NOT NULL,
  start_time     DATETIME NOT NULL,
  end_time       DATETIME NOT NULL,
  total_amount   DECIMAL(9,2) NOT NULL,
  price_detail   JSON NOT NULL                 COMMENT 'days, hours, rates used',
  code           CHAR(6) NOT NULL,
  status         ENUM('booked','arrived','cancelled') NOT NULL DEFAULT 'booked'
                 COMMENT 'upcoming/current/past is derived from the times',
  vehicle        JSON NULL                     COMMENT 'copy of the driver vehicle at booking time',
  payment_label  VARCHAR(60) NOT NULL DEFAULT 'Pay at location',
  created_at     DATETIME NOT NULL,
  updated_at     DATETIME NOT NULL,
  KEY idx_slot_time (slot_id, start_time, end_time),
  KEY idx_driver (driver_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

PAYMENT_METHODS_DDL = """
CREATE TABLE IF NOT EXISTS payment_methods (
  id         BIGINT AUTO_INCREMENT PRIMARY KEY,
  user_id    BIGINT NOT NULL,
  brand      VARCHAR(20) NOT NULL,
  last4      CHAR(4) NOT NULL                  COMMENT 'display only: card numbers are never stored',
  label      VARCHAR(60),
  is_default TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL,
  KEY idx_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

SPOT_FEEDBACK_DDL = """
CREATE TABLE IF NOT EXISTS spot_feedback (
  id         BIGINT AUTO_INCREMENT PRIMARY KEY,
  slot_id    BIGINT NOT NULL,
  user_id    BIGINT NOT NULL,
  value      ENUM('free','taken') NOT NULL,
  created_at DATETIME NOT NULL,
  KEY idx_slot (slot_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

TRAINING_EXAMPLES_DDL = """
CREATE TABLE IF NOT EXISTS training_examples (
  id              BIGINT AUTO_INCREMENT PRIMARY KEY,
  trainer_id      BIGINT NOT NULL,
  photo_path      VARCHAR(255) NOT NULL,
  lat             DOUBLE NULL,
  lng             DOUBLE NULL,
  prompt_version  VARCHAR(10) NOT NULL,
  model           VARCHAR(100) NULL,
  analysis        JSON NULL      COMMENT 'raw VLM analysis at labeling time',
  ai              JSON NULL      COMMENT 'AI answers to the trainer questions',
  labels          JSON NOT NULL  COMMENT 'trainer (gold) answers',
  scores          JSON NULL      COMMENT 'question -> AI correct?',
  correct         INT NOT NULL DEFAULT 0,
  total           INT NOT NULL DEFAULT 0,
  lesson          VARCHAR(400) NOT NULL DEFAULT '' COMMENT 'rule the trainer teaches the AI',
  lesson_active   TINYINT(1) NOT NULL DEFAULT 0,
  created_at      DATETIME NOT NULL,
  updated_at      DATETIME NOT NULL,
  KEY ix_lesson (lesson_active, updated_at)
) ENGINE=InnoDB
"""

TRAINING_EVAL_RUNS_DDL = """
CREATE TABLE IF NOT EXISTS training_eval_runs (
  id              BIGINT AUTO_INCREMENT PRIMARY KEY,
  status          ENUM('running','done','failed') NOT NULL,
  started_at      DATETIME NOT NULL,
  finished_at     DATETIME NULL,
  prompt_version  VARCHAR(10) NOT NULL,
  lessons         INT NOT NULL DEFAULT 0,
  done            INT NOT NULL DEFAULT 0,
  total           INT NOT NULL DEFAULT 0,
  score           DOUBLE NULL     COMMENT 'detection score now',
  baseline        DOUBLE NULL     COMMENT 'same photos, score at labeling time',
  per_question    JSON NULL
) ENGINE=InnoDB
"""

ALL_DDL = [PARK_CHECKS_DDL, USERS_DDL, PARKING_SLOTS_DDL, SLOT_PHOTOS_DDL, SELLER_APPLICATIONS_DDL,
           BOOKINGS_DDL, PAYMENT_METHODS_DDL, SPOT_FEEDBACK_DDL, TRAINING_EXAMPLES_DDL, TRAINING_EVAL_RUNS_DDL]


def _columns(c, table: str) -> set[str]:
    return {r[0].lower() for r in c.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = :t"),
        {"t": table})}


def migrate(engine: Engine) -> list[str]:
    """One-time v1 -> v2. Drops the Phase 3 test tables (street_spots, listings, old bookings,
    old spot_feedback) and adds profile columns to users. Accounts and park_checks are kept."""
    done = []
    with engine.begin() as c:
        if _columns(c, "street_spots") or _columns(c, "listings"):
            for t in ("street_spots", "listings"):
                c.execute(text(f"DROP TABLE IF EXISTS {t}"))
            done.append("dropped v1 street_spots/listings")
        if (cols := _columns(c, "bookings")) and "slot_id" not in cols:
            c.execute(text("DROP TABLE bookings"))
            done.append("dropped v1 bookings")
        if (cols := _columns(c, "spot_feedback")) and "slot_id" not in cols:
            c.execute(text("DROP TABLE spot_feedback"))
            done.append("dropped v1 spot_feedback")
        if (cols := _columns(c, "parking_slots")) and "spot_colors" not in cols:
            c.execute(text("ALTER TABLE parking_slots ADD COLUMN spot_colors JSON NULL AFTER curb_color"))
            done.append("parking_slots.spot_colors")
        if (cols := _columns(c, "parking_slots")) and "meter_post_id" not in cols:
            c.execute(text("ALTER TABLE parking_slots ADD COLUMN meter_post_id VARCHAR(20) NULL AFTER meter_seen, "
                           "ADD COLUMN meter JSON NULL AFTER meter_post_id"))
            done.append("parking_slots.meter_post_id, meter")
        user_cols = _columns(c, "users")
        if user_cols:
            for col, typ in USER_NEW_COLUMNS.items():
                if col not in user_cols:
                    c.execute(text(f"ALTER TABLE users ADD COLUMN {col} {typ}"))
                    done.append(f"users.{col}")
    return done


def ensure_app_schema(engine: Engine) -> None:
    migrate(engine)
    with engine.begin() as c:
        for ddl in ALL_DDL:
            c.execute(text(ddl))
