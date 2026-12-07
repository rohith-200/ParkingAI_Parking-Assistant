"""Print every field of the 4 DataSF parking datasets, straight from the live API.

Needs internet, so it is skipped in the normal `pytest` run. Run it with:

    pytest -m datasf -s                                   # all 4 datasets
    pytest -m datasf -s -k street_sweeping                # one dataset
    pytest -m datasf -s -k "meter_policies or parking_regs"

For each dataset it prints:
  - every column from the dataset's official metadata: field name, type, display name,
    how many of 200 sample rows have a value, one example value, description;
  - keys that appear in rows but not in the metadata (e.g. nested geometry);
and asserts the columns our import depends on still exist (so a renamed field fails loudly).
It also writes data/samples/fields_<dataset>.md, handy for the report.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from app.ingest.transforms import REQUIRED_FIELDS
from app.services.datasf import DATASETS, DataSFService

pytestmark = pytest.mark.datasf

SAMPLE_ROWS = 200
OUT_DIR = Path("data/samples")


def _short(value, width: int) -> str:
    if value is None:
        return ""
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    s = " ".join(s.split())
    return s if len(s) <= width else s[: width - 1] + "…"


@pytest.fixture(scope="module")
def svc():
    s = DataSFService(timeout=60)
    try:
        s.count("parking_regs")
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"DataSF not reachable: {exc}")
    yield s
    s.close()


@pytest.mark.parametrize("key", list(DATASETS))
class TestDataSFFields:
    def test_print_all_fields(self, svc: DataSFService, key: str):
        cols = svc.columns(key)
        rows = svc.sample(key, n=SAMPLE_ROWS)
        total = svc.count(key)

        filled = {c["fieldName"]: 0 for c in cols}
        example: dict[str, object] = {}
        extra_keys: set[str] = set()
        for r in rows:
            for k, v in r.items():
                if k not in filled:
                    extra_keys.add(k)
                    continue
                if v not in (None, "", [], {}):
                    filled[k] += 1
                    example.setdefault(k, v)

        term_w = shutil.get_terminal_size((160, 40)).columns
        ex_w = 34
        desc_w = max(20, term_w - 28 - 12 - 24 - 9 - ex_w - 10)

        print("\n" + "=" * term_w)
        print(f"{key}  ({DATASETS[key]})   rows: {total:,}   columns in metadata: {len(cols)}")
        print("=" * term_w)
        print(f"{'field':<28}{'type':<12}{'display name':<24}{'filled':>9}  {'example':<{ex_w}}  description")
        print("-" * term_w)
        for c in cols:
            f = c["fieldName"]
            print(
                f"{_short(f, 27):<28}{_short(c['dataTypeName'], 11):<12}{_short(c['name'], 23):<24}"
                f"{filled.get(f, 0):>4}/{len(rows):<4}  {_short(example.get(f), ex_w):<{ex_w}}  "
                f"{_short(c['description'], desc_w)}"
            )
        if extra_keys:
            print(f"\nkeys in rows but not in metadata: {sorted(extra_keys)}")

        # markdown copy for the report
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        md = [f"# {key} ({DATASETS[key]}) — {total:,} rows\n", "| field | type | name | filled | example | description |",
              "| --- | --- | --- | --- | --- | --- |"]
        for c in cols:
            f = c["fieldName"]
            md.append(f"| `{f}` | {c['dataTypeName']} | {c['name']} | {filled.get(f, 0)}/{len(rows)} | "
                      f"{_short(example.get(f), 40).replace('|', '/')} | {_short(c['description'], 120).replace('|', '/')} |")
        (OUT_DIR / f"fields_{key}.md").write_text("\n".join(md) + "\n")

        seen = set(filled) | extra_keys
        missing = [f for f in REQUIRED_FIELDS[key] if f not in seen]
        assert not missing, f"{key}: fields our import needs are missing from DataSF: {missing}"
