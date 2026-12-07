"""Tab 1 (Find), tab 3 (Upload street spot), place details and bookings."""
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine

from app.database import get_engine
from app.routers.park import LAT, LNG, MAX_PHOTO_BYTES
from app.security import CurrentUser, current_user
from app.services import bookings as bk
from app.services import search as search_svc
from app.services import street
from app.services.slots import get_slot, now_naive, photos_for, place_dict, street_dict

router = APIRouter(tags=["find, upload & book"])

CurbColor = Literal["red", "yellow", "white", "green", "blue", "grey", "unknown"]


# ------------------------------------------------------------------ tab 1: find
@router.get("/parking/search")
def search(lat: float = Query(..., **LAT), lng: float = Query(..., **LNG),
           start: datetime | None = Query(None, description="Default now (SF local time)"),
           end: datetime | None = Query(None, description="Default start + 1 hour"),
           types: str = Query("street,garage,private", description="comma-separated: street, garage, private"),
           radius_m: int = Query(1000, ge=100, le=5000),
           at: datetime | None = Query(None, description="Testing only: pretend it is this time"),
           engine: Engine = Depends(get_engine)) -> dict:
    wanted = tuple(t.strip() for t in types.split(",") if t.strip())
    if not wanted or any(t not in search_svc.TYPES for t in wanted):
        raise HTTPException(422, "types must be from: street, garage, private")
    return search_svc.search(engine, lat, lng, radius_m=radius_m, start=start, end=end, types=wanted, at=at)


@router.get("/parking-slots/{slot_id}")
def slot_details(slot_id: int, engine: Engine = Depends(get_engine)) -> dict:
    now = now_naive()
    with engine.connect() as c:
        s = get_slot(c, slot_id)
        photos = photos_for(c, slot_ids=[slot_id]).get(slot_id, [])
    if s["type"] == "street_parking_slot":
        return street_dict(s, photos[0]["url"] if photos else None, now)
    return place_dict(s, photos, now)


@router.get("/parking-slots/{slot_id}/quote")
def slot_quote(slot_id: int, start: datetime, end: datetime, engine: Engine = Depends(get_engine)) -> dict:
    """Is it free for this time, and what does it cost? (shown on the Book screen as the user picks times)"""
    return bk.quote(engine, slot_id, start, end)


# ------------------------------------------------------------------ tab 3: share a street spot
class StreetSpotIn(BaseModel):
    photo_id: str
    lat: float = Field(..., **LAT)
    lng: float = Field(..., **LNG)
    cars_fit: int = Field(..., ge=1, le=10, description="How many cars can fit?")
    curb_color: CurbColor | None = Field(None, description="grey = unpainted. Optional when spot_colors is given")
    spot_colors: list[CurbColor] | None = Field(None, max_length=10,
                                                description="Color of each space, e.g. ['grey', 'blue']. Length = cars_fit")
    meter_seen: bool = Field(..., description="Do you see a parking meter?")
    meter_post_id: str | None = Field(None, max_length=20, description="Meter picked from upload 'meters' (DataSF post ID)")
    no_parking_zone: Literal["yes", "no", "not_sure"] = Field(..., description="Is it a no-parking zone?")
    driveway: bool = Field(..., description="Is it in front of a driveway / home entrance?")
    at: datetime | None = Field(None, description="Testing only")


class FeedbackIn(BaseModel):
    value: Literal["free", "taken"]
    at: datetime | None = None


@router.post("/parking-slots/street/photo")
async def upload_street_photo(photo: UploadFile = File(...), lat: float = Form(..., **LAT), lng: float = Form(..., **LNG),
                              analyze: bool = Form(False, description="true = Let AI analyze"),
                              at: datetime | None = Form(None), user: CurrentUser = Depends(current_user),
                              engine: Engine = Depends(get_engine)) -> dict:
    """Step 1. analyze=false: 'Enter details myself'. analyze=true: AI fills the 5 answers for review."""
    data = await photo.read()
    if not data:
        raise HTTPException(400, "Empty photo")
    if len(data) > MAX_PHOTO_BYTES:
        raise HTTPException(413, "Photo larger than 10 MB")
    return street.upload_photo(engine, data, lat, lng, analyze=analyze, at=at)


@router.post("/parking-slots/street", status_code=201)
def save_street_spot(body: StreetSpotIn, user: CurrentUser = Depends(current_user),
                     engine: Engine = Depends(get_engine)) -> dict:
    """Step 2. Save with the user's (or confirmed AI) answers. Visible in Find for 20 minutes.
    Only unpainted, green and blue (disabled placard) spaces can be shared."""
    if body.curb_color is None and not body.spot_colors:
        raise HTTPException(422, "Give curb_color or spot_colors")
    return street.save(engine, user.id, body.photo_id, body.lat, body.lng,
                       body.model_dump(include={"cars_fit", "curb_color", "spot_colors", "meter_seen", "meter_post_id", "no_parking_zone", "driveway"}),
                       at=body.at)


@router.post("/parking-slots/{slot_id}/feedback")
def street_feedback(slot_id: int, body: FeedbackIn, user: CurrentUser = Depends(current_user),
                    engine: Engine = Depends(get_engine)) -> dict:
    """'free' = still free (shown 20 more minutes), 'taken' = hide it."""
    return street.feedback(engine, slot_id, user.id, body.value, at=body.at)


# ------------------------------------------------------------------ bookings (driver)
class BookingIn(BaseModel):
    slot_id: int
    start_time: datetime = Field(..., examples=["2026-12-02T09:00:00"])
    end_time: datetime = Field(..., examples=["2026-12-02T12:00:00"])
    at: datetime | None = Field(None, description="Testing only")


class BookingChange(BaseModel):
    start_time: datetime | None = Field(None, description="Upcoming bookings only")
    end_time: datetime | None = None
    at: datetime | None = None


class AtIn(BaseModel):
    at: datetime | None = None


@router.post("/bookings", status_code=201)
def create_booking(body: BookingIn, user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    return bk.create(engine, user, body.slot_id, body.start_time, body.end_time, at=body.at)


@router.get("/bookings")
def my_bookings(when: Literal["upcoming", "current", "past"] | None = None, user: CurrentUser = Depends(current_user),
                engine: Engine = Depends(get_engine)) -> dict:
    """{current: [...], upcoming: [...], past: [...]} (past includes cancelled)."""
    return bk.list_for(engine, driver_id=user.id, when=when)


@router.get("/bookings/{booking_id}")
def get_booking(booking_id: int, user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    return bk.get(engine, user, booking_id)


@router.patch("/bookings/{booking_id}")
def change_booking(booking_id: int, body: BookingChange, user: CurrentUser = Depends(current_user),
                   engine: Engine = Depends(get_engine)) -> dict:
    """Upcoming: change start and/or end. Current: end only."""
    if body.start_time is None and body.end_time is None:
        raise HTTPException(422, "Give start_time and/or end_time")
    return bk.modify(engine, user, booking_id, body.start_time, body.end_time, at=body.at)


@router.post("/bookings/{booking_id}/cancel")
def cancel_booking(booking_id: int, body: AtIn | None = None, user: CurrentUser = Depends(current_user),
                   engine: Engine = Depends(get_engine)) -> dict:
    """Upcoming only. A booking in progress can't be cancelled."""
    return bk.cancel(engine, user, booking_id, at=body.at if body else None)
