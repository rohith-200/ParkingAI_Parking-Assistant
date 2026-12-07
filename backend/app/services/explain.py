"""Turn rule-engine Facts into a driver-friendly answer.

1. Ask the Nebius LLM (strict JSON) to phrase the facts.
2. Guardrail: the headline must agree with the verdict (illegal -> "No", unsure -> "Not sure",
   legal -> "Yes"). If not, or if Nebius fails, use a deterministic template instead.
The app always shows the verdict colour and times from Facts, never from LLM text.
"""
from __future__ import annotations

import json
import logging
import time

from app.rules.engine import Facts
from app.services import nebius
from app.services.prompts import EXPLAIN_SCHEMA, EXPLAIN_SYSTEM, Explanation

log = logging.getLogger(__name__)

_EXPECTED_START = {"illegal": "no", "unsure": "not sure", "legal": "yes", "legal_with_limits": "yes"}


def template(f: Facts) -> Explanation:
    if f.verdict == "illegal":
        headline = "No, you can't park here right now."
        if f.can_park_from_text:
            headline = f"No, you can't park here until {f.can_park_from_text}."
    elif f.verdict == "legal_with_limits":
        headline = f"Yes, you can park here until {f.leave_by_text}." if f.leave_by_text else "Yes, you can park here, with limits."
    elif f.verdict == "legal":
        headline = "Yes, you can park here."
    else:
        headline = "Not sure: please check the posted signs."
    explanation = " ".join(r.rstrip(".") + "." for r in f.reasons[:3])
    return Explanation(headline=headline, explanation=explanation, tips=f.warnings[:3])


def headline_agrees(verdict: str, headline: str) -> bool:
    h = headline.strip().lower()
    expected = _EXPECTED_START[verdict]
    if expected == "no":
        return h.startswith("no") and not h.startswith("not sure")
    return h.startswith(expected)


def explain(f: Facts) -> tuple[Explanation, str, str | None, int, str | None]:
    """Returns (explanation, source 'llm'|'template'|'template_after_llm_disagreed', model, latency_ms, error)."""
    t0 = time.perf_counter()
    try:
        res = nebius.llm_json(EXPLAIN_SYSTEM, "FACTS:\n" + json.dumps(f.for_llm(), indent=1), EXPLAIN_SCHEMA)
        exp = Explanation.model_validate(res.data)
        if headline_agrees(f.verdict, exp.headline):
            return exp, "llm", res.model, res.latency_ms, None
        log.warning("LLM headline %r disagrees with verdict %s; using template", exp.headline, f.verdict)
        return (template(f), "template_after_llm_disagreed", res.model, res.latency_ms,
                f"LLM headline contradicted verdict: {exp.headline!r}")
    except Exception as exc:  # noqa: BLE001 - Nebius down, no key, bad JSON: the app must still answer
        log.warning("LLM explanation failed (%s); using template", exc)
        return (template(f), "template", None, int((time.perf_counter() - t0) * 1000),
                f"{type(exc).__name__}: {str(exc)[:300]}")
