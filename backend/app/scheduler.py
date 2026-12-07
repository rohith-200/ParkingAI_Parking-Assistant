"""Runs the DataSF import every day inside the FastAPI process (APScheduler).

- Daily at INGEST_HOUR:INGEST_MINUTE in America/Los_Angeles (default 03:20).
- On startup, if any city table is empty, or the last successful import is older than 24 h (the laptop
  was off or asleep at 03:20), an import starts right away in the background.
- A MySQL named lock in run_ingest() stops two imports overlapping (server + CLI).
Turn off with ENABLE_SCHEDULER=false in .env (e.g. while running tests).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import text

from app.config import get_settings
from app.database import engine
from app.ingest.loader import run_ingest
from app.ingest.schema import SPECS, ensure_schema

log = logging.getLogger("scheduler")
JOB_ID = "daily_datasf_ingest"
_scheduler: BackgroundScheduler | None = None


def _job() -> None:
    log.info("scheduled DataSF ingest starting")
    results = run_ingest(engine)
    for r in results:
        log.info("ingest %s: %s (%s rows)", r["dataset"], r["status"], r.get("rows_loaded"))


def _any_table_empty() -> bool:
    ensure_schema(engine)
    with engine.connect() as conn:
        return any(conn.execute(text(f"SELECT COUNT(*) FROM {s.table}")).scalar() == 0 for s in SPECS.values())


def _import_stale(hours: int = 24) -> bool:
    with engine.connect() as conn:
        last = conn.execute(text("SELECT MAX(finished_at) FROM ingest_runs WHERE status = 'success'")).scalar()
    return last is None or last < datetime.now() - timedelta(hours=hours)


def start_scheduler() -> BackgroundScheduler | None:
    global _scheduler
    s = get_settings()
    if not s.enable_scheduler or _scheduler is not None:
        return _scheduler
    tz = ZoneInfo(s.timezone)
    _scheduler = BackgroundScheduler(timezone=tz)
    _scheduler.add_job(_job, CronTrigger(hour=s.ingest_hour, minute=s.ingest_minute, timezone=tz), id=JOB_ID,
                       max_instances=1, coalesce=True, misfire_grace_time=3 * 3600, replace_existing=True)
    try:
        if s.ingest_on_startup_if_empty and (_any_table_empty() or _import_stale()):
            log.info("a city table is empty or the last import is over 24 h old -> importing now in the background")
            _scheduler.add_job(_job, "date", run_date=datetime.now(tz) + timedelta(seconds=5), id="startup_ingest")
    except Exception as exc:  # noqa: BLE001 - DB down must not stop the API from starting
        log.warning("could not check city tables at startup: %s", exc)
    _scheduler.start()
    log.info("scheduler started; next ingest at %s", next_run_time())
    return _scheduler


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler:
        _scheduler.shutdown(wait=False)
        _scheduler = None


def next_run_time() -> str | None:
    job = _scheduler.get_job(JOB_ID) if _scheduler else None
    return job.next_run_time.isoformat() if job and job.next_run_time else None
