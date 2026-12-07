"""DataSF (Socrata) client for the four parking datasets.

Notes from checking the live API on 2026-11-23:
- data.sfgov.org now 302-redirects to data.sf.gov, so we call data.sf.gov directly.
- fqfu-vcqd (old meters id used in the Fall report) returns empty records -> dropped.
- 8vzz-qzz9 (meters) has location and cap color but NO hours or rates.
- qq7v-hds4 (Meter Policies) has per-meter schedules + hourly rates, joined on post_id/postid.
- Row counts: sweeping ~37.9k, meters ~38.8k, regulations ~7.8k -> must page.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from typing import Any

from sodapy import Socrata

from app.config import get_settings

log = logging.getLogger(__name__)

DATASETS: dict[str, str] = {
    "street_sweeping": "yhqp-riqs",
    "parking_meters": "8vzz-qzz9",
    "meter_policies": "qq7v-hds4",
    "parking_regs": "hi6h-neyh",
    # "parking_meters_old": "fqfu-vcqd",  # empty records as of Nov 2026 - do not use
}

PAGE_SIZE = 10_000


class DataSFService:
    def __init__(self, timeout: int = 90) -> None:
        settings = get_settings()
        self.client = Socrata(settings.datasf_domain, settings.datasf_app_token or None, timeout=timeout)
        if not settings.datasf_app_token:
            log.warning("DATASF_APP_TOKEN not set: requests may be throttled.")

    # -- small helpers -----------------------------------------------------
    def _get(self, dataset_id: str, retries: int = 3, **params: Any) -> list[dict]:
        """One SODA request with simple retry/backoff."""
        for attempt in range(1, retries + 1):
            try:
                return self.client.get(dataset_id, **params)
            except Exception as exc:  # noqa: BLE001
                if attempt == retries:
                    raise
                wait = 2 ** attempt
                log.warning("DataSF %s failed (%s); retry %d in %ss", dataset_id, exc, attempt, wait)
                time.sleep(wait)
        return []

    def count(self, key: str, where: str | None = None) -> int:
        params: dict[str, Any] = {"select": "count(*) AS n"}
        if where:
            params["where"] = where
        rows = self._get(DATASETS[key], **params)
        return int(rows[0]["n"]) if rows else 0

    def columns(self, key: str) -> list[dict]:
        """Official column list from the dataset's metadata:
        [{'fieldName': 'weekday', 'dataTypeName': 'text', 'name': 'WeekDay', 'description': '...'}, ...]"""
        meta = self.client.get_metadata(DATASETS[key])
        return [
            {
                "fieldName": c.get("fieldName", ""),
                "dataTypeName": c.get("dataTypeName", ""),
                "name": c.get("name", ""),
                "description": (c.get("description") or "").strip(),
            }
            for c in meta.get("columns", [])
        ]

    def sample(self, key: str, n: int = 3) -> list[dict]:
        return self._get(DATASETS[key], limit=n)

    def group_count(self, key: str, column: str, limit: int = 50) -> list[dict]:
        """e.g. group_count('street_sweeping', 'weekday') -> [{'weekday': 'Mon', 'n': '6000'}, ...]"""
        return self._get(
            DATASETS[key],
            select=f"{column}, count(*) AS n",
            group=column,
            order="n DESC",
            limit=limit,
        )

    def iter_all(self, key: str, page_size: int = PAGE_SIZE, where: str | None = None) -> Iterator[list[dict]]:
        """Yield every row in pages. Ordered by :id so offsets are stable."""
        offset = 0
        while True:
            params: dict[str, Any] = {"limit": page_size, "offset": offset, "order": ":id"}
            if where:
                params["where"] = where
            page = self._get(DATASETS[key], **params)
            if not page:
                return
            yield page
            offset += len(page)
            if len(page) < page_size:
                return

    def fetch_all(self, key: str, **kwargs: Any) -> list[dict]:
        rows: list[dict] = []
        for page in self.iter_all(key, **kwargs):
            rows.extend(page)
            log.info("%s: %d rows so far", key, len(rows))
        return rows

    def close(self) -> None:
        self.client.close()
