"""Day-1 exploration of the DataSF parking datasets.

Run from backend/:
    python -m scripts.explore_datasf            # summary of all 4 datasets
    python -m scripts.explore_datasf --full     # also downloads every row to data/samples/<name>_all.json

What it prints for each dataset: row count, every column seen (with how often it is
empty), 2 sample rows, and value counts for the columns the rules engine depends on.
Samples are written to data/samples/ so you can open them in VS Code.
"""
from __future__ import annotations

import argparse
import json
import logging
from collections import Counter
from pathlib import Path

from app.services.datasf import DATASETS, DataSFService

SAMPLES_DIR = Path("data/samples")

# Columns whose values the rules engine needs to understand.
KEY_COLUMNS = {
    "street_sweeping": ["weekday", "fromhour", "tohour", "week1", "week5", "holidays", "cnnrightleft", "blockside"],
    "parking_meters": ["active_meter_flag", "cap_color", "meter_type", "on_offstreet_type"],
    "meter_policies": ["scheduletype", "dayofweek", "timelimitminutes"],
    "parking_regs": ["regulation", "days", "hrlimit", "rpparea1"],
}

# Columns that must exist, or the later code breaks.
REQUIRED = {
    "street_sweeping": ["cnn", "weekday", "fromhour", "tohour", "line", "cnnrightleft"],
    "parking_meters": ["post_id", "latitude", "longitude", "active_meter_flag"],
    "meter_policies": ["postid", "dayofweek", "starttime", "endtime", "scheduletype"],
    "parking_regs": ["regulation", "days", "hrs_begin", "hrs_end", "shape"],
}


def column_report(rows: list[dict]) -> list[tuple[str, int, int]]:
    """(column, present_count, empty_count) over the given rows."""
    present: Counter = Counter()
    empty: Counter = Counter()
    for r in rows:
        for k, v in r.items():
            present[k] += 1
            if v in (None, "", [], {}):
                empty[k] += 1
    return [(k, present[k], empty[k]) for k in sorted(present)]


def short(value: object, width: int = 70) -> str:
    s = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    return s if len(s) <= width else s[: width - 3] + "..."


def explore(svc: DataSFService, key: str, full: bool) -> dict:
    ds_id = DATASETS[key]
    print("\n" + "=" * 78)
    print(f"{key}  ({ds_id})")
    print("=" * 78)

    total = svc.count(key)
    print(f"rows: {total:,}")

    probe = svc.sample(key, n=500)  # enough to see real column coverage
    print(f"\ncolumns (over first {len(probe)} rows): name | present | empty")
    cols = column_report(probe)
    for name, p, e in cols:
        if not name.startswith(":@computed"):
            print(f"  {name:<28} {p:>4}  {e:>4}")

    missing = [c for c in REQUIRED[key] if c not in {c for c, _, _ in cols}]
    print("\nREQUIRED columns:", "all present" if not missing else f"MISSING {missing}")

    print("\nsample rows:")
    for row in probe[:2]:
        print("  {")
        for k, v in row.items():
            if not k.startswith(":@computed"):
                print(f"    {k}: {short(v)}")
        print("  }")

    print("\nvalue counts (whole dataset):")
    for col in KEY_COLUMNS[key]:
        try:
            groups = svc.group_count(key, col, limit=12)
            pretty = ", ".join(f"{g.get(col, '<null>')}={g['n']}" for g in groups)
            print(f"  {col}: {pretty}")
        except Exception as exc:  # noqa: BLE001
            print(f"  {col}: (failed: {exc})")

    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    (SAMPLES_DIR / f"{key}_sample.json").write_text(json.dumps(probe[:50], indent=2))

    if full:
        rows = svc.fetch_all(key)
        (SAMPLES_DIR / f"{key}_all.json").write_text(json.dumps(rows))
        print(f"\nfull download: {len(rows):,} rows -> {SAMPLES_DIR / (key + '_all.json')}")

    return {"key": key, "rows": total, "missing_required": missing}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true", help="download every row of each dataset")
    parser.add_argument("--only", choices=list(DATASETS), help="explore a single dataset")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    svc = DataSFService()
    results = []
    try:
        for key in [args.only] if args.only else DATASETS:
            results.append(explore(svc, key, args.full))
    finally:
        svc.close()

    print("\n" + "=" * 78 + "\nSUMMARY")
    for r in results:
        flag = "OK" if not r["missing_required"] else f"MISSING {r['missing_required']}"
        print(f"  {r['key']:<16} {r['rows']:>8,} rows   {flag}")
    print(f"\nSamples written to {SAMPLES_DIR.resolve()}")


if __name__ == "__main__":
    main()
