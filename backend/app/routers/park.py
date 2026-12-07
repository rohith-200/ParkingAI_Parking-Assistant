"""Feature 1 endpoints: Can I park here?"""
from dataclasses import asdict
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine

from app.database import get_engine
from app.rules.calendar import now_sf
from app.rules.context import lookup
from app.rules.summary import rule_list
from app.security import CurrentUser, optional_user
from app.services import ai_feedback
from app.services.park_check import run_check

router = APIRouter(prefix="/park", tags=["park"])

MAX_PHOTO_BYTES = 10 * 1024 * 1024
# San Francisco bounding box: rejects swapped lat/lng and test points from elsewhere
LAT = dict(ge=37.69, le=37.84)
LNG = dict(ge=-122.56, le=-122.32)


class ParkCheckIn(BaseModel):
    lat: float = Field(..., **LAT, examples=[37.80004])
    lng: float = Field(..., **LNG, examples=[-122.4352])
    at: datetime | None = Field(None, description="Check for this time instead of now (SF local if no timezone)",
                                examples=["2026-12-01T07:00:00"])
    side: str | None = Field(None, description="Override the street side: North, South, East, West, L or R")
    rpp_area: str | None = Field(None, description="Residential permit area letter the driver holds")
    disabled_placard: bool = False
    accuracy_m: float | None = Field(None, description="GPS accuracy from the phone, in meters")


@router.post("/check")
def check(body: ParkCheckIn, user: CurrentUser | None = Depends(optional_user),
          engine: Engine = Depends(get_engine)) -> dict:
    """City-data-only check (fast, no photo). Login optional."""
    return run_check(engine, body.lat, body.lng, at=body.at, side=body.side, rpp_area=body.rpp_area,
                     disabled_placard=body.disabled_placard, accuracy_m=body.accuracy_m,
                     user_id=user.id if user else None)


@router.post("/check-photo")
async def check_photo(
    photo: UploadFile = File(...),
    lat: float = Form(..., **LAT),
    lng: float = Form(..., **LNG),
    at: datetime | None = Form(None),
    side: str | None = Form(None),
    rpp_area: str | None = Form(None),
    disabled_placard: bool = Form(False),
    accuracy_m: float | None = Form(None),
    user: CurrentUser | None = Depends(optional_user),
    engine: Engine = Depends(get_engine),
) -> dict:
    """Same as /park/check plus a curb photo read by the Nebius VLM."""
    data = await photo.read()
    if not data:
        raise HTTPException(400, "Empty photo")
    if len(data) > MAX_PHOTO_BYTES:
        raise HTTPException(413, "Photo larger than 10 MB")
    return run_check(engine, lat, lng, at=at, side=side, rpp_area=rpp_area, disabled_placard=disabled_placard,
                     accuracy_m=accuracy_m, photo=data, user_id=user.id if user else None)


@router.get("/rules")
def rules(lat: float = Query(..., **LAT), lng: float = Query(..., **LNG), side: str | None = None,
          engine: Engine = Depends(get_engine)) -> dict:
    """Every matched city rule for a point: a readable list for the app, plus the raw rows."""
    today = now_sf().date()
    ctx = lookup(engine, lat, lng, side_hint=side, on_date=today)
    out = asdict(ctx)
    if ctx.meter:
        out["meter"]["policies"] = out["meter"]["policies"][:60]
    return {"street": ctx.street, "side": ctx.side, "side_confident": ctx.side_confident,
            "rules": rule_list(ctx, today), "raw": out}


# ------------------------------------------------------------------ tab 2 static info
DISCLAIMER = ("Results may be uncertain. They are based on San Francisco open data and, if you add one, your photo. "
              "Posted signs, curb paint and temporary restrictions (construction, events) always take priority. "
              "Check them before you leave your car.")
STREET_ONLY = "This check is only for street parking. It does not apply to garages, parking lots or private parking."

# Source: SFMTA Color Curb Program (sfmta.com/ColorCurbs, sf.gov/get-color-curb), checked Nov 26, 2026.
CURB_COLORS = [
    {"color": "red", "name": "Red", "hex": "#D32F2F", "meaning": "No stopping or parking at any time.",
     "details": "Used at corners, bus stops, fire hydrants, curb ramps and next to driveways. Active 24 hours."},
    {"color": "yellow", "name": "Yellow", "hex": "#F9A825", "meaning": "Commercial loading only, during the posted hours.",
     "details": "For trucks and commercial vehicles loading goods. Outside the posted hours it is regular parking."},
    {"color": "white", "name": "White", "hex": "#ECEFF1", "meaning": "Passenger loading or unloading only.",
     "details": "Stay with your vehicle. Active during the posted hours; otherwise regular parking."},
    {"color": "green", "name": "Green", "hex": "#2E7D32", "meaning": "Short-term parking: 10, 15 or 30 minutes.",
     "details": "The limit and hours are on the curb or a sign. Outside those hours it is regular parking."},
    {"color": "blue", "name": "Blue", "hex": "#1565C0", "meaning": "Only for vehicles with a disabled parking placard or plate.",
     "details": "Active 24 hours a day."},
    {"color": "grey", "name": "Unpainted", "hex": "#9E9E9E", "meaning": "Regular parking.",
     "details": "Follow the posted signs, meters, time limits and street sweeping times."},
]


@router.get("/meters")
def nearby_meters(lat: float = Query(..., **LAT), lng: float = Query(..., **LNG),
                  engine: Engine = Depends(get_engine)) -> list[dict]:
    """City meters (DataSF) on the same side of the same block as the point: ID, cap color, rate and
    time limit now, today's schedule. 'suggested' marks the nearest regular meter."""
    from app.services import meters
    return meters.candidates(engine, lat, lng, now_sf().replace(tzinfo=None))


@router.get("/ai-accuracy")
def ai_accuracy(engine: Engine = Depends(get_engine)) -> dict:
    """How often users had to correct the photo AI, per question. The app flags 'weak_fields' for checking."""
    return ai_feedback.accuracy(engine)


@router.get("/info")
def park_info() -> dict:
    """Static text for the 'Can I park here?' tab: disclaimer, street-only note, curb color guide."""
    return {"disclaimer": DISCLAIMER, "street_only": STREET_ONLY, "curb_colors": CURB_COLORS}
