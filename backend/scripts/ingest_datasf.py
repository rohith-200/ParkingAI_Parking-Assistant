"""Import DataSF parking data into MySQL.

Run from backend/:
    python -m scripts.ingest_datasf                          # all 4 datasets from data.sf.gov
    python -m scripts.ingest_datasf --only street_sweeping   # one dataset
    python -m scripts.ingest_datasf --from-files data/samples   # from explore_datasf --full downloads
    python -m scripts.ingest_datasf --status                 # what is loaded, when, how many rows

The FastAPI server also runs this every day automatically (see app/scheduler.py).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from app.database import engine
from app.ingest.loader import file_fetcher, ingest_status, run_ingest
from app.ingest.schema import SPECS


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--only", choices=list(SPECS), action="append", help="dataset(s) to import (repeatable)")
    p.add_argument("--from-files", metavar="FOLDER", help="read <key>_all.json files instead of calling the API")
    p.add_argument("--status", action="store_true", help="print import status and exit")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if a.status:
        print(json.dumps(ingest_status(engine), indent=2, default=str))
        return 0

    if a.from_files:
        results = run_ingest(engine, a.only, fetcher=file_fetcher(a.from_files), source="file")
    else:
        results = run_ingest(engine, a.only)

    print(f"\n{'dataset':<18}{'status':<10}{'fetched':>9}{'loaded':>9}{'skipped':>9}   skip reasons / error")
    for r in results:
        detail = r.get("error") or json.dumps(r.get("skip_reasons", {}))
        print(f"{r['dataset']:<18}{r['status']:<10}{r.get('rows_fetched', 0):>9,}{r.get('rows_loaded', 0):>9,}"
              f"{r.get('rows_skipped', 0):>9,}   {detail}")
    return 0 if all(r["status"] == "success" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
