"""Nebius Token Factory client (OpenAI-compatible).

Two entry points used by the app:
    vlm_json(image_bytes, prompt, schema)  -> dict   (curb photo -> JSON)
    llm_json(system, user, schema)         -> dict   (facts -> driver answer)

Both ask for strict JSON-schema output first. Not every Nebius model supports
`json_schema`, so on a 400 we retry once with `json_object` and validate ourselves.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from openai import (APIConnectionError, APITimeoutError, BadRequestError, NotFoundError, OpenAI,
                    PermissionDeniedError)
from PIL import Image, ImageOps

from app.config import get_settings

log = logging.getLogger(__name__)

MAX_IMAGE_SIDE = 1024  # px; smaller upload, faster VLM, still enough to see curb paint


class NebiusError(RuntimeError):
    pass


@dataclass
class NebiusResult:
    data: dict
    model: str
    json_mode: str        # "json_schema" or "json_object"
    latency_ms: int
    raw_text: str


@lru_cache
def get_client() -> OpenAI:
    s = get_settings()
    if not s.nebius_api_key:
        raise NebiusError("NEBIUS_API_KEY is not set in backend/.env")
    return OpenAI(base_url=s.nebius_base_url, api_key=s.nebius_api_key, timeout=s.nebius_timeout_seconds, max_retries=1)


# ---------------------------------------------------------------- helpers
def prepare_image(image_bytes: bytes, max_side: int = MAX_IMAGE_SIDE) -> str:
    """Fix phone rotation, shrink, re-encode as JPEG, return a data: URL."""
    img = Image.open(io.BytesIO(image_bytes))
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_json_text(text: str) -> dict:
    """Parse model output that should be JSON; tolerate ```json fences and leading prose."""
    cleaned = _FENCE.sub("", text.strip()).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start != -1 and end > start:
            return json.loads(cleaned[start : end + 1])
        raise


def _chat_json(model: str, messages: list[dict], schema: dict, schema_name: str, max_tokens: int) -> NebiusResult:
    client = get_client()
    formats: list[tuple[str, dict]] = [
        ("json_schema", {"type": "json_schema", "json_schema": {"name": schema_name, "schema": schema, "strict": True}}),
        ("json_object", {"type": "json_object"}),
    ]
    last_exc: Exception | None = None
    for mode, response_format in formats:
        t0 = time.perf_counter()
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                response_format=response_format,
                temperature=0,
                max_tokens=max_tokens,
            )
        except BadRequestError as exc:  # model does not support this response_format
            log.warning("%s rejected %s: %s", model, mode, exc)
            last_exc = exc
            continue
        except (PermissionDeniedError, NotFoundError) as exc:  # wrong model id / no access: retrying won't help
            raise NebiusError(f"{model}: no access or unknown model ({exc.status_code}). "
                              "Run `python -m scripts.smoke_nebius --list` and fix the model id in .env") from exc
        except (APITimeoutError, APIConnectionError) as exc:
            raise NebiusError(f"{model}: Nebius unreachable or timed out ({type(exc).__name__})") from exc
        latency = int((time.perf_counter() - t0) * 1000)
        text = resp.choices[0].message.content or ""
        try:
            data = parse_json_text(text)
        except (json.JSONDecodeError, ValueError) as exc:
            last_exc = exc
            log.warning("%s returned non-JSON in %s mode: %r", model, mode, text[:200])
            continue
        return NebiusResult(data=data, model=model, json_mode=mode, latency_ms=latency, raw_text=text)
    raise NebiusError(f"{model}: no valid JSON response ({last_exc})")


# ---------------------------------------------------------------- public API
def vlm_json(image_bytes: bytes, prompt: str, schema: dict, schema_name: str = "spot_analysis",
             model: str | None = None, max_tokens: int = 600) -> NebiusResult:
    model = model or get_settings().nebius_vlm_model
    schema_hint = "\nReturn ONLY a JSON object matching this JSON schema:\n" + json.dumps(schema)
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": prompt + schema_hint},
            {"type": "image_url", "image_url": {"url": prepare_image(image_bytes)}},
        ],
    }]
    return _with_fallbacks(model, get_settings().nebius_vlm_fallback_models,
                           lambda m: _chat_json(m, messages, schema, schema_name, max_tokens))


def _with_fallbacks(primary: str, fallbacks: str, call) -> NebiusResult:
    """Try the primary model, then each fallback; raise the last error if all fail."""
    models = [primary] + [m.strip() for m in fallbacks.split(",") if m.strip() and m.strip() != primary]
    errors = []
    for m in models:
        try:
            return call(m)
        except NebiusError as exc:
            errors.append(str(exc))
            log.warning("model %s failed: %s", m, exc)
    raise NebiusError(" | ".join(errors))


def llm_json(system: str, user: str, schema: dict, schema_name: str = "answer",
             model: str | None = None, max_tokens: int = 500) -> NebiusResult:
    model = model or get_settings().nebius_llm_model
    messages = [
        {"role": "system", "content": system + "\nReturn ONLY a JSON object matching this JSON schema:\n" + json.dumps(schema)},
        {"role": "user", "content": user},
    ]
    return _with_fallbacks(model, get_settings().nebius_llm_fallback_models,
                           lambda m: _chat_json(m, messages, schema, schema_name, max_tokens))


def list_models() -> list[str]:
    return sorted(m.id for m in get_client().models.list().data)


def ping(model: str | None = None) -> dict[str, Any]:
    """Cheapest possible call, for /health and smoke tests."""
    model = model or get_settings().nebius_llm_model
    t0 = time.perf_counter()
    resp = get_client().chat.completions.create(
        model=model, messages=[{"role": "user", "content": "Reply with the single word: pong"}], max_tokens=5, temperature=0
    )
    return {"model": model, "reply": (resp.choices[0].message.content or "").strip(),
            "latency_ms": int((time.perf_counter() - t0) * 1000)}
