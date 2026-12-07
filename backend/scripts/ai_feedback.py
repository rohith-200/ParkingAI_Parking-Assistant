"""How good is the photo AI, according to the users who corrected it?

Run from backend/:
    python -m scripts.ai_feedback                         # accuracy per question + curb color confusion
    python -m scripts.ai_feedback --list                  # every photo: AI answer vs user answer
    python -m scripts.ai_feedback --export data/ai_feedback.jsonl   # dataset for prompt tuning / fine-tuning
"""
from __future__ import annotations

import argparse
from pathlib import Path

from app.database import engine
from app.services import ai_feedback as fb


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--export", type=Path)
    a = ap.parse_args()

    if a.export:
        a.export.parent.mkdir(parents=True, exist_ok=True)
        print(f"wrote {fb.export_jsonl(engine, a.export)} rows to {a.export}")
        return
    if a.list:
        for p in fb.pairs(engine):
            mark = "OK " if not p["corrected"] else "FIX"
            print(f"{mark} #{p['slot_id']} {p['created_at'][:16]}  {p['photo']}")
            for k in p["corrected"]:
                print(f"      {fb.LABELS[k]:<26} AI={p['ai'][k]!s:<9} user={p['user'][k]}")
        return

    r = fb.accuracy(engine)
    print(f"Confirmed AI analyses: {r['samples']}   fully correct: {r['fully_correct']} ({_pct(r['fully_correct_rate'])})")
    if r["note"]:
        print(r["note"])
    print(f"\n{'Question':<28}{'Correct':>10}{'Accuracy':>10}")
    for k, f in r["fields"].items():
        print(f"{f['label']:<28}{f['correct']:>6}/{f['total']:<3}{_pct(f['accuracy']):>10}{'  <- often wrong' if f['weak'] else ''}")
    print(f"\nCars fit, mean absolute error: {r['cars_fit_mean_abs_error']}")
    print("\nCurb color (rows = AI said, columns = user said):")
    for ai, row in sorted(r["curb_confusion"].items()):
        print(f"  {ai:<8} " + "  ".join(f"{u}:{n}" for u, n in sorted(row.items())))


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:.0f}%"


if __name__ == "__main__":
    main()
