"""Offline tests for day-1 setup: no MySQL, no DataSF, no Nebius needed."""
import io
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from openai import BadRequestError
from PIL import Image

from app.main import app
from app.services import datasf, nebius
from app.services.prompts import SPOT_SCHEMA, SpotAnalysis


# ------------------------------------------------------------------ /health
def test_health_responds_even_without_database():
    r = TestClient(app).get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] in {"ok", "degraded"}
    assert body["datasf"]["domain"] == "data.sf.gov"
    assert "ok" in body["database"]


# ------------------------------------------------------------------ DataSF paging
class FakeSocrata:
    def __init__(self, total: int):
        self.rows = [{"id": i} for i in range(total)]
        self.calls = []

    def get(self, dataset_id, limit=1000, offset=0, **kw):
        self.calls.append((dataset_id, limit, offset, kw.get("order")))
        return self.rows[offset : offset + limit]

    def close(self):
        pass


@pytest.mark.parametrize("total", [0, 5, 10, 25])
def test_iter_all_pages_until_empty(total):
    svc = datasf.DataSFService.__new__(datasf.DataSFService)
    svc.client = FakeSocrata(total)
    rows = [r for page in svc.iter_all("parking_regs", page_size=10) for r in page]
    assert [r["id"] for r in rows] == list(range(total))
    assert all(call[3] == ":id" for call in svc.client.calls), "paging must be ordered for stable offsets"


def test_dead_meter_dataset_not_used():
    assert "fqfu-vcqd" not in datasf.DATASETS.values()
    assert datasf.DATASETS["meter_policies"] == "qq7v-hds4"


# ------------------------------------------------------------------ Nebius helpers
def test_parse_json_text_handles_fences_and_prose():
    assert nebius.parse_json_text('```json\n{"a": 1}\n```') == {"a": 1}
    assert nebius.parse_json_text('Sure! Here it is: {"a": 2} hope that helps') == {"a": 2}


def test_prepare_image_shrinks_and_encodes():
    img = Image.new("RGB", (4032, 3024), (100, 100, 100))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    url = nebius.prepare_image(buf.getvalue())
    assert url.startswith("data:image/jpeg;base64,")
    import base64
    out = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))
    assert max(out.size) == 1024


def _fake_resp(text):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


def test_falls_back_to_json_object_when_schema_mode_rejected(monkeypatch):
    calls = []

    def create(**kw):
        calls.append(kw["response_format"]["type"])
        if kw["response_format"]["type"] == "json_schema":
            raise BadRequestError("unsupported", response=SimpleNamespace(status_code=400, request=None, headers={}), body=None)
        return _fake_resp(json.dumps({"scene_description": "plain curb", "is_street_parking_photo": True,
                                      "empty_slots": 1,
                                      "slots": [{"position": "left", "curb_painted": False, "curb_color": "grey",
                                                 "confidence": 0.9}],
                                      "curb_stencil_text": [], "signs": [], "parking_meter_visible": True,
                                      "fire_hydrant_visible": False, "driveway_visible": False, "notes": ""}))

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(nebius, "get_client", lambda: fake_client)

    img = Image.new("RGB", (200, 100)); buf = io.BytesIO(); img.save(buf, format="JPEG")
    res = nebius.vlm_json(buf.getvalue(), "prompt", SPOT_SCHEMA, model="test-model")
    assert calls == ["json_schema", "json_object"]
    assert res.json_mode == "json_object"
    assert SpotAnalysis.model_validate(res.data).empty_slots == 1


# ------------------------------------------------------------------ VLM guardrails (real failure on test2.jpeg)
def test_unpainted_curb_cannot_be_green_and_traffic_signs_are_dropped():
    test2_like = {
        "scene_description": "Plain concrete curb with a gap between two parked red cars.",
        "is_street_parking_photo": True, "empty_slots": 1,
        "slots": [{"position": "right", "curb_painted": False, "curb_color": "green", "confidence": 0.9}],
        "curb_stencil_text": [],
        "signs": [{"text": "NO LEFT TURN 7-10 AM 3-7 PM MON-FRI", "kind": "turn_restriction"},
                  {"text": "NO PARKING 6AM TO 8AM TUES AND THURS STREET SWEEPING", "kind": "street_sweeping"}],
        "parking_meter_visible": False, "fire_hydrant_visible": False, "driveway_visible": False, "notes": "",
    }
    spot = SpotAnalysis.model_validate(test2_like).normalized()
    assert spot.slots[0].curb_color == "grey" and spot.slots[0].confidence <= 0.5
    assert [s.kind for s in spot.parking_signs()] == ["street_sweeping"]


def test_painted_curb_keeps_its_color():
    test1_like = {"is_street_parking_photo": True, "empty_slots": 1,
                  "slots": [{"position": "center", "curb_painted": True, "curb_color": "green", "confidence": 0.95}]}
    assert SpotAnalysis.model_validate(test1_like).normalized().slots[0].curb_color == "green"


def test_schema_and_model_agree():
    from app.services.prompts import SPOT_SCHEMA
    # every field the model must send exists in the Pydantic model; the rest are v2 / derived fields
    assert set(SPOT_SCHEMA["required"]) <= set(SpotAnalysis.model_fields)
    assert set(SpotAnalysis.model_fields) - set(SPOT_SCHEMA["required"]) == {"empty_slots", "slots", "driveway_visible",
                                                                             "guardrails"}


def test_llm_falls_back_to_next_model_on_403(monkeypatch):
    """Nov 26: Qwen3-235B started returning 403 mid-day; the fallback model must answer instead."""
    tried = []

    def fake_chat(model, messages, schema, schema_name, max_tokens):
        tried.append(model)
        if model == "primary/model":
            raise nebius.NebiusError("primary/model: no access or unknown model (403)")
        return nebius.NebiusResult(data={"headline": "Yes"}, model=model, json_mode="json_schema", latency_ms=1, raw_text="")

    monkeypatch.setattr(nebius, "_chat_json", fake_chat)
    monkeypatch.setattr(nebius, "get_settings", lambda: type("S", (), {
        "nebius_llm_model": "primary/model", "nebius_llm_fallback_models": "backup/model, other/model"})())
    res = nebius.llm_json("sys", "user", {"type": "object"})
    assert tried == ["primary/model", "backup/model"] and res.model == "backup/model"


def test_all_models_failing_raises_with_every_reason(monkeypatch):
    def fail(model, *a):
        raise nebius.NebiusError(f"{model} down")
    monkeypatch.setattr(nebius, "_chat_json", fail)
    monkeypatch.setattr(nebius, "get_settings", lambda: type("S", (), {
        "nebius_llm_model": "a", "nebius_llm_fallback_models": "b"})())
    with pytest.raises(nebius.NebiusError, match="a down .* b down"):
        nebius.llm_json("sys", "user", {"type": "object"})
