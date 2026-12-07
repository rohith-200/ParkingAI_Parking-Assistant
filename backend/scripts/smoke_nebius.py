"""Nebius smoke tests: key works, models exist, JSON output works, VLM reads an image.

Run from backend/:
    python -m scripts.smoke_nebius --list                      # show model ids you can use
    python -m scripts.smoke_nebius                             # ping + LLM + VLM (synthetic image)
    python -m scripts.smoke_nebius --image path/to/curb.jpg    # VLM on a real photo (use your Fall photos!)
    python -m scripts.smoke_nebius --image a.jpg --image b.jpg # several photos

Prints PASS/FAIL per step, latency, and which JSON mode the model accepted.
Exit code 1 if any step fails.
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from app.config import get_settings
from app.services import nebius
from app.services.prompts import (EXPLAIN_SCHEMA, EXPLAIN_SYSTEM, SPOT_PROMPT, SPOT_SCHEMA, Explanation,
                                  SpotAnalysis)

# Fixed facts, the same shape the rules engine will produce on Nov 25.
SAMPLE_FACTS = {
    # Tue 4:30 PM, metered 9 AM-6 PM with a 2 h limit, sweeping Wed 6-8 AM.
    # The 2 h limit only applies while the meter runs, so it ends at 6 PM; after that the car may
    # stay overnight. The real deadline is sweeping at 6 AM Wednesday.
    "street": "CHESTNUT ST, 2100 block, north side",
    "checked_at_text": "Tue 4:30 PM",
    "verdict": "legal_with_limits",
    "pay_required": True,
    "hourly_rate_text": "$3.00/hr",
    "pay_until_text": "6:00 PM today",
    "estimated_cost_text": "$4.50 if you stay until 6:00 PM",
    "time_limit_text": "2 hours, only while the meter is running (until 6:00 PM)",
    "leave_by_text": "6:00 AM tomorrow (Wed)",
    "leave_by_reason": "Street sweeping Wed 6:00-8:00 AM",
    "reasons": [
        "Metered block: pay $3.00/hr until 6:00 PM today, 2 hour limit while metered",
        "After 6:00 PM parking is free with no time limit",
        "Street sweeping Wed 6:00-8:00 AM: move before 6:00 AM tomorrow",
    ],
}


def synthetic_curb_image() -> bytes:
    """A crude street drawing: road, sidewalk, red curb on the left, grey curb, one parked car.
    Only proves the image pipeline works; use real photos to judge accuracy."""
    img = Image.new("RGB", (1024, 640), (120, 120, 125))         # asphalt
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 1024, 260], fill=(200, 200, 195))          # sidewalk
    d.rectangle([0, 260, 300, 285], fill=(210, 30, 30))           # red curb
    d.rectangle([300, 260, 1024, 285], fill=(170, 170, 170))      # grey curb
    d.rectangle([650, 300, 980, 470], fill=(20, 60, 160))         # parked car body
    d.ellipse([690, 440, 760, 510], fill=(15, 15, 15))
    d.ellipse([870, 440, 940, 510], fill=(15, 15, 15))
    d.rectangle([330, 120, 345, 255], fill=(90, 90, 90))          # meter pole
    d.rectangle([318, 90, 357, 125], fill=(60, 60, 60))           # meter head
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def step(name: str) -> None:
    print(f"\n--- {name} " + "-" * max(0, 60 - len(name)))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", action="store_true", help="list available model ids and exit")
    parser.add_argument("--image", action="append", default=[], help="path to a street photo (repeatable)")
    parser.add_argument("--vlm-model")
    parser.add_argument("--llm-model")
    args = parser.parse_args()

    s = get_settings()
    vlm_model = args.vlm_model or s.nebius_vlm_model
    llm_model = args.llm_model or s.nebius_llm_model
    failures = 0

    step("1. API key + model list")
    try:
        models = nebius.list_models()
        print(f"PASS  {len(models)} models visible")
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL  {exc}\n      Check NEBIUS_API_KEY and NEBIUS_BASE_URL in backend/.env")
        return 1

    if args.list:
        vision = [m for m in models if any(t in m.lower() for t in ("vl", "vision", "llava", "pixtral", "gemma-3"))]
        print("\nLikely vision models:\n  " + "\n  ".join(vision or ["(none matched - check the Nebius console)"]))
        print("\nAll models:\n  " + "\n  ".join(models))
        return 0

    ok = {}
    for label, m in (("VLM", vlm_model), ("LLM", llm_model)):
        ok[label] = m in models
        if ok[label]:
            print(f"PASS  {label} model found: {m}")
        else:
            failures += 1
            print(f"FAIL  {label} model '{m}' is not available to your key.")
            print(f"      Run `python -m scripts.smoke_nebius --list` and set NEBIUS_{label}_MODEL in backend/.env")

    if ok["LLM"]:
        step("2. Ping LLM")
        try:
            print("PASS ", nebius.ping(llm_model))
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"FAIL  {exc}")

        step("3. LLM explains facts as JSON")
        try:
            res = nebius.llm_json(EXPLAIN_SYSTEM, "FACTS:\n" + json.dumps(SAMPLE_FACTS, indent=2), EXPLAIN_SCHEMA,
                                  model=llm_model)
            Explanation.model_validate(res.data)
            print(f"PASS  {res.latency_ms} ms, json mode = {res.json_mode}")
            print(json.dumps(res.data, indent=2))
        except Exception as exc:  # noqa: BLE001 - report and continue
            failures += 1
            print(f"FAIL  {type(exc).__name__}: {exc}")
    else:
        step("2-3. LLM steps skipped (fix NEBIUS_LLM_MODEL first)")

    if ok["VLM"]:
        step("4. VLM reads curb photo(s) as JSON")
        images: list[tuple[str, bytes]] = [(p, Path(p).read_bytes()) for p in args.image]
        if not images:
            images = [("synthetic test image (red curb left, 1 car, meter)", synthetic_curb_image())]
        for label, data in images:
            print(f"\nimage: {label}")
            try:
                res = nebius.vlm_json(data, SPOT_PROMPT, SPOT_SCHEMA, model=vlm_model, max_tokens=1200)
                spot = SpotAnalysis.model_validate(res.data)
                fixed = spot.normalized()
                print(f"PASS  {res.latency_ms} ms, json mode = {res.json_mode}")
                print("raw model output:")
                print(json.dumps(res.data, indent=2))
                print("after guardrails -> slots:",
                      [f"{s.position}:{s.curb_color}({s.confidence:.2f})" for s in fixed.slots],
                      "| parking signs:", [f"{s.kind}: {s.text}" for s in fixed.parking_signs()] or "none")
            except Exception as exc:  # noqa: BLE001 - report and continue
                failures += 1
                print(f"FAIL  {type(exc).__name__}: {exc}")
    else:
        step("4. VLM step skipped (fix NEBIUS_VLM_MODEL first)")

    print("\n" + ("ALL PASSED" if not failures else f"{failures} STEP(S) FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
