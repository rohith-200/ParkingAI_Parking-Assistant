"""Admin only (emails in ADMIN_EMAILS): DataSF import and seller application review.

You can also review applications from the terminal: python -m scripts.admin_review
"""
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends
from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine

from app.database import get_engine
from app.ingest.loader import ingest_status, run_ingest
from app.ingest.schema import SPECS
from app.scheduler import next_run_time
from app.security import CurrentUser, require_admin
from app.services import sellers

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/ingest/status")
def status(admin: CurrentUser = Depends(require_admin), engine: Engine = Depends(get_engine)) -> dict:
    return {"next_scheduled_run": next_run_time(), "datasets": ingest_status(engine)}


@router.post("/ingest", status_code=202)
def trigger(background: BackgroundTasks, dataset: str | None = None, admin: CurrentUser = Depends(require_admin),
            engine: Engine = Depends(get_engine)) -> dict:
    keys = [dataset] if dataset else list(SPECS)
    background.add_task(run_ingest, engine, keys)
    return {"started": keys, "check": "/admin/ingest/status"}


@router.get("/applications")
def applications(status: Literal["pending", "approved", "rejected", "all"] = "pending",
                 admin: CurrentUser = Depends(require_admin), engine: Engine = Depends(get_engine)) -> list[dict]:
    return sellers.admin_list(engine, None if status == "all" else status)


class Review(BaseModel):
    note: str | None = Field(None, max_length=500, description="Required when rejecting")


@router.post("/applications/{app_id}/approve")
def approve(app_id: int, body: Review | None = None, admin: CurrentUser = Depends(require_admin),
            engine: Engine = Depends(get_engine)) -> dict:
    return sellers.approve(engine, app_id, admin.id, body.note if body else None)


@router.post("/applications/{app_id}/reject")
def reject(app_id: int, body: Review, admin: CurrentUser = Depends(require_admin),
           engine: Engine = Depends(get_engine)) -> dict:
    return sellers.reject(engine, app_id, admin.id, body.note or "")
