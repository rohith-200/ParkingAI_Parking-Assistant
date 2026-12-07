"""Parking AI backend entry point.

Run from the backend/ folder:
    python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
`--host 0.0.0.0` is required so your phone can reach the laptop over Wi-Fi.
"""
import logging
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.app_schema import ensure_app_schema
from app.database import db_ping, engine
from app.ingest.schema import ensure_schema
from app.routers import admin, auth, park, places, seller, trainer
from app.services import training
from app.scheduler import next_run_time, start_scheduler, stop_scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("main")


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        ensure_schema(engine)       # city_* tables (filled by the DataSF import)
        ensure_app_schema(engine)   # park_checks, and later users/spots/listings/bookings
        training.refresh_lessons(engine)   # trainer lessons -> VLM prompt
    except Exception as exc:  # noqa: BLE001 - start anyway; /health shows the DB problem
        log.error("could not create tables: %s", exc)
    start_scheduler()       # daily DataSF import; no-op if ENABLE_SCHEDULER=false
    yield
    stop_scheduler()


app = FastAPI(title="Parking AI", version="0.5.0", lifespan=lifespan)

@app.exception_handler(Exception)
async def server_error(request, exc):
    """Unexpected errors: full traceback in the terminal, a readable reason in the app (instead of a bare 500)."""
    logging.getLogger("parking_ai").exception("%s %s failed", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": f"Server error: {type(exc).__name__}: {str(exc)[:200]}"})


# Dev only: the Expo app on your phone calls from varying origins.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

for r in (auth, park, places, seller, admin, trainer):
    app.include_router(r.router)

# photos (curb checks, captured spots) served at /uploads/...
_uploads = Path(get_settings().upload_dir)
_uploads.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=_uploads), name="uploads")


@app.get("/health")
def health() -> dict:
    settings = get_settings()
    db_ok, db_detail = db_ping()
    return {
        "status": "ok" if db_ok else "degraded",
        "version": app.version,
        "database": {"ok": db_ok, "detail": db_detail},
        "nebius": {
            "api_key_set": bool(settings.nebius_api_key),
            "vlm_model": settings.nebius_vlm_model,
            "llm_model": settings.nebius_llm_model,
        },
        "datasf": {"domain": settings.datasf_domain, "token_set": bool(settings.datasf_app_token),
                   "next_import": next_run_time()},
    }
