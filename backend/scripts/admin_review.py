"""Review seller applications from the terminal (you are the admin).

Run from backend/:
    python -m scripts.admin_review                       # list pending applications
    python -m scripts.admin_review --all                 # list every application
    python -m scripts.admin_review --approve 3           # approve #3 -> place goes live, seller console unlocks
    python -m scripts.admin_review --reject 3 --reason "Photos don't show the parking area"
"""
from __future__ import annotations

import argparse
import sys

from fastapi import HTTPException

from app.app_schema import ensure_app_schema
from app.database import engine
from app.services import sellers


def show(a: dict) -> None:
    kind = a["business_type"] + (f" ({a['business_type_other']})" if a["business_type_other"] else "")
    print(f"\n#{a['id']}  [{a['status'].upper()}]  submitted {a['submitted_at']}")
    print(f"  {a['business_name'] or '(no business name)'} - {kind}")
    print(f"  contact : {a['contact_name']}, {a['phone']}, {a['email']}")
    print(f"  address : {a['address']}  ({a['lat']:.5f}, {a['lng']:.5f})")
    print(f"  slots   : {a['total_slots']}   rates: ${a['price_per_hour']:.2f}/hr"
          + (f", ${a['price_per_day']:.2f}/day" if a["price_per_day"] is not None else ""))
    print(f"  hours   : {a['hours_text']}")
    if a["description"]:
        print(f"  about   : {a['description']}")
    if a["rules_text"]:
        print(f"  rules   : {a['rules_text']}")
    print(f"  photos  : {len(a['photos'])}  " + "  ".join(p["url"] for p in a["photos"]))
    if a["review_note"]:
        print(f"  note    : {a['review_note']}")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--all", action="store_true")
    p.add_argument("--approve", type=int, metavar="ID")
    p.add_argument("--reject", type=int, metavar="ID")
    p.add_argument("--reason", help="required with --reject; shown to the applicant")
    a = p.parse_args()
    ensure_app_schema(engine)
    try:
        if a.approve:
            print(sellers.approve(engine, a.approve, None))
        elif a.reject:
            print(sellers.reject(engine, a.reject, None, a.reason or ""))
        else:
            apps = sellers.admin_list(engine, None if a.all else "pending")
            if not apps:
                print("No applications" + ("" if a.all else " waiting for review") + ".")
            for x in apps:
                show(x)
            print("\nPhotos open at http://localhost:8000<url> while the server is running.")
    except HTTPException as e:
        print(f"Error: {e.detail}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
