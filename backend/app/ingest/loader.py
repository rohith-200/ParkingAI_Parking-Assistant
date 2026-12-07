"""Daily DataSF -> MySQL import.

For each dataset:
  1. fetch every row from data.sf.gov in pages (or read a saved JSON file)
  2. transform; skip bad rows and count the reason
  3. bulk insert into <table>_new (same schema, created with CREATE TABLE ... LIKE)
  4. sanity check: at least 1 row, and not less than MIN_RATIO of what is live now
  5. RENAME TABLE swap -> the app switches to new data in one atomic step
  6. record the run in ingest_runs
If anything fails, the live table is untouched and the error is logged in ingest_runs.
"""
from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.ingest.schema import SPECS, TableSpec, ensure_schema
from app.ingest.transforms import TRANSFORMS

log = logging.getLogger("ingest")

BATCH = 2000
MIN_RATIO = 0.5          # refuse a swap that would lose more than half the rows
LOCK_NAME = "parkingai_datasf_ingest"

PageFetcher = Callable[[str], Iterable[list[dict]]]


# ------------------------------------------------------------------ fetchers
def api_fetcher(key: str) -> Iterator[list[dict]]:
    from app.services.datasf import DataSFService

    svc = DataSFService()
    where = None
    if key == "meter_policies":  # only schedules that are still valid
        where = f"enddate >= '{date.today().isoformat()}T00:00:00'"
    try:
        yield from svc.iter_all(key, where=where)
    finally:
        svc.close()


def file_fetcher(folder: str | Path) -> PageFetcher:
    """Read data/samples/<key>_all.json written by `explore_datasf --full`."""
    folder = Path(folder)

    def fetch(key: str) -> Iterator[list[dict]]:
        rows = json.loads((folder / f"{key}_all.json").read_text())
        for i in range(0, len(rows), BATCH):
            yield rows[i : i + BATCH]

    return fetch


# ------------------------------------------------------------------ SQL helpers
def _insert_sql(spec: TableSpec, table: str) -> str:
    cols = ", ".join(spec.columns)
    vals = ", ".join("ST_GeomFromGeoJSON(%s)" if c == spec.geom_column else "%s" for c in spec.columns)
    return f"INSERT INTO {table} ({cols}) VALUES ({vals})"


def _insert_batch(cur, sql: str, batch: list[tuple], skipped: Counter) -> int:
    """executemany; if the batch is rejected, retry row by row and skip only the bad rows."""
    try:
        cur.executemany(sql, batch)
        return len(batch)
    except Exception as exc:  # noqa: BLE001
        log.warning("batch insert failed (%s); retrying row by row", str(exc)[:120])
        ok = 0
        for row in batch:
            try:
                cur.execute(sql, row)
                ok += 1
            except Exception as row_exc:  # noqa: BLE001
                skipped["db_rejected"] += 1
                log.debug("row rejected: %s", row_exc)
        return ok


def _count(cur, table: str) -> int:
    cur.execute(f"SELECT COUNT(*) FROM {table}")
    return int(cur.fetchone()[0])


# ------------------------------------------------------------------ one dataset
def load_dataset(engine: Engine, key: str, pages: Iterable[list[dict]], source: str = "api",
                 today: date | None = None) -> dict:
    spec = SPECS[key]
    transform = TRANSFORMS[key]
    new_table, old_table = f"{spec.table}_new", f"{spec.table}_old"
    started = datetime.now()
    fetched = loaded = 0
    skipped: Counter = Counter()
    previous = None

    with engine.begin() as conn:
        run_id = conn.execute(
            text("INSERT INTO ingest_runs (dataset, source, status, started_at) VALUES (:d, :s, 'running', :t)"),
            {"d": key, "s": source, "t": started},
        ).lastrowid

    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        cur.execute(f"DROP TABLE IF EXISTS {new_table}")
        cur.execute(f"CREATE TABLE {new_table} LIKE {spec.table}")
        sql = _insert_sql(spec, new_table)

        batch: list[tuple] = []
        for page in pages:
            for r in page:
                fetched += 1
                row, why = transform(r, today) if key == "meter_policies" else transform(r)
                if why:
                    skipped[why] += 1
                    continue
                batch.append(tuple(row[c] for c in spec.columns))
                if len(batch) >= BATCH:
                    loaded += _insert_batch(cur, sql, batch, skipped)
                    raw.commit()
                    batch.clear()
            log.info("%s: fetched %d, loaded %d", key, fetched, loaded)
        if batch:
            loaded += _insert_batch(cur, sql, batch, skipped)
        raw.commit()

        previous = _count(cur, spec.table)
        if loaded == 0:
            raise RuntimeError("0 rows loaded; keeping the current table")
        if previous and loaded < MIN_RATIO * previous:
            raise RuntimeError(f"only {loaded} rows vs {previous} live (<{MIN_RATIO:.0%}); keeping the current table")

        cur.execute(f"DROP TABLE IF EXISTS {old_table}")
        cur.execute(f"RENAME TABLE {spec.table} TO {old_table}, {new_table} TO {spec.table}")
        cur.execute(f"DROP TABLE {old_table}")
        raw.commit()
        status, error = "success", None
    except Exception as exc:  # noqa: BLE001
        raw.rollback()
        try:
            raw.cursor().execute(f"DROP TABLE IF EXISTS {new_table}")
        except Exception:  # noqa: BLE001
            pass
        status, error = "failed", f"{type(exc).__name__}: {exc}"
        log.error("%s ingest failed: %s", key, error)
    finally:
        raw.close()

    result = {
        "dataset": key, "status": status, "rows_fetched": fetched, "rows_loaded": loaded,
        "rows_skipped": sum(skipped.values()), "skip_reasons": dict(skipped), "previous_rows": previous,
        "error": error, "seconds": round((datetime.now() - started).total_seconds(), 1),
    }
    with engine.begin() as conn:
        conn.execute(
            text("""UPDATE ingest_runs SET status=:st, finished_at=:ft, rows_fetched=:rf, rows_loaded=:rl,
                    rows_skipped=:rs, skip_reasons=:sr, previous_rows=:pr, error=:er WHERE id=:id"""),
            {"st": status, "ft": datetime.now(), "rf": fetched, "rl": loaded, "rs": result["rows_skipped"],
             "sr": json.dumps(result["skip_reasons"]), "pr": previous, "er": error, "id": run_id},
        )
    return result


# ------------------------------------------------------------------ all datasets
def run_ingest(engine: Engine, keys: Iterable[str] | None = None, fetcher: PageFetcher = api_fetcher,
               source: str = "api") -> list[dict]:
    """Import the given datasets (default: all 4). Only one import runs at a time (MySQL named lock)."""
    keys = list(keys or SPECS)
    ensure_schema(engine)
    results: list[dict] = []
    with engine.connect() as lock_conn:
        got = lock_conn.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": LOCK_NAME}).scalar()
        if got != 1:
            log.warning("another ingest is already running; skipping")
            return [{"dataset": k, "status": "skipped", "error": "another ingest is running"} for k in keys]
        try:
            for key in keys:
                log.info("=== %s ===", key)
                try:
                    pages = fetcher(key)
                except Exception as exc:  # noqa: BLE001
                    results.append({"dataset": key, "status": "failed", "error": str(exc)})
                    continue
                results.append(load_dataset(engine, key, pages, source=source))
        finally:
            lock_conn.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": LOCK_NAME})
    return results


def ingest_status(engine: Engine) -> dict:
    """Latest run per dataset + live row counts, for GET /admin/ingest/status."""
    ensure_schema(engine)
    out: dict[str, dict] = {}
    with engine.connect() as conn:
        for key, spec in SPECS.items():
            last = conn.execute(
                text("""SELECT status, started_at, finished_at, rows_loaded, rows_skipped, error
                        FROM ingest_runs WHERE dataset=:d ORDER BY id DESC LIMIT 1"""), {"d": key}
            ).mappings().first()
            last_ok = conn.execute(
                text("SELECT MAX(finished_at) FROM ingest_runs WHERE dataset=:d AND status='success'"), {"d": key}
            ).scalar()
            live = conn.execute(text(f"SELECT COUNT(*) FROM {spec.table}")).scalar()
            out[key] = {
                "table": spec.table, "live_rows": live, "last_success_at": last_ok,
                "last_run": dict(last) if last else None,
            }
    return out
