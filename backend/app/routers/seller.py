"""Seller console: application (locked until admin approval), place info, rates, bookings, earnings."""
from datetime import datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine

from app.database import get_engine
from app.routers.park import LAT, LNG
from app.security import CurrentUser, current_user
from app.services import sellers
from app.services.slots import read_photos

router = APIRouter(prefix="/seller", tags=["seller console"])


def _days(v: str | None) -> list[int] | None:
    return [int(x) for x in v.split(",") if x.strip()] if v else None


async def _form(contact_name, phone, email, business_name, business_type, business_type_other, address, lat, lng,
                total_slots, description, rules_text, is_24h, open_time, close_time, open_days, price_per_hour,
                price_per_day, agreed) -> dict:
    return {"contact_name": contact_name.strip(), "phone": phone.strip(), "email": email.strip().lower(),
            "business_name": business_name, "business_type": business_type, "business_type_other": business_type_other,
            "address": address.strip(), "lat": lat, "lng": lng, "total_slots": total_slots, "description": description,
            "rules_text": rules_text, "is_24h": is_24h, "open_time": open_time, "close_time": close_time,
            "open_days": _days(open_days), "price_per_hour": price_per_hour, "price_per_day": price_per_day,
            "agreed": agreed}


# The same multipart form for apply and resubmit (fields + 1..6 photos)
def application_form(
    contact_name: str = Form(..., min_length=1, max_length=100),
    phone: str = Form(..., min_length=7, max_length=30),
    email: str = Form(..., max_length=255),
    business_name: str | None = Form(None, max_length=150),
    business_type: Literal["garage", "hotel", "motel", "restaurant", "mall", "office", "residential", "other"] = Form(...),
    business_type_other: str | None = Form(None, max_length=60),
    address: str = Form(..., min_length=3, max_length=255),
    lat: float = Form(..., **LAT),
    lng: float = Form(..., **LNG),
    total_slots: int = Form(..., ge=1, le=1000),
    description: str | None = Form(None, max_length=1000),
    rules_text: str | None = Form(None, max_length=2000, description="Rules, regulations, how to park"),
    is_24h: bool = Form(False),
    open_time: str | None = Form(None, description="HH:MM"),
    close_time: str | None = Form(None, description="HH:MM (earlier than open = overnight)"),
    open_days: str | None = Form("0,1,2,3,4,5,6", description="Mon=0 ... Sun=6"),
    price_per_hour: Decimal = Form(..., ge=0, le=500),
    price_per_day: Decimal | None = Form(None, ge=0, le=5000),
    agreed: bool = Form(..., description="I am allowed to rent these parking spaces"),
):
    return locals()


@router.get("/status")
def seller_status(user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    """none | pending | approved | rejected, with the application and (once approved) the place."""
    return sellers.status(engine, user)


@router.post("/applications", status_code=201)
async def apply(form: dict = Depends(application_form), photos: list[UploadFile] = File(...),
                user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    """'Set up your place': sends the request to the admin."""
    return sellers.apply(engine, user, await _form(**form), await read_photos(photos))


@router.put("/applications/current")
async def resubmit(form: dict = Depends(application_form), photos: list[UploadFile] | None = File(None),
                   user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    """Edit a rejected application and send it again (new photos replace the old ones)."""
    return sellers.resubmit(engine, user, await _form(**form), await read_photos(photos))


# ------------------------------------------------------------------ approved sellers
class PlacePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=150)
    business_name: str | None = Field(None, max_length=150)
    phone: str | None = Field(None, max_length=30)
    email: str | None = Field(None, max_length=255)
    address: str | None = Field(None, max_length=255)
    lat: float | None = Field(None, **LAT)
    lng: float | None = Field(None, **LNG)
    description: str | None = Field(None, max_length=1000)
    rules_text: str | None = Field(None, max_length=2000)
    is_24h: bool | None = None
    open_time: str | None = None
    close_time: str | None = None
    open_days: list[int] | None = None
    total_slots: int | None = Field(None, ge=1, le=1000)
    price_per_hour: Decimal | None = Field(None, ge=0, le=500)
    price_per_day: Decimal | None = Field(None, ge=0, le=5000)
    is_open: bool | None = Field(None, description="Open / closed switch: closed places are hidden from Find")


@router.get("/place")
def get_place(user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    return sellers.get_place(engine, user)


@router.patch("/place")
def update_place(body: PlacePatch, user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    """Location info tab and Rates tab both save here."""
    return sellers.update_place(engine, user, body.model_dump(exclude_unset=True))


@router.post("/place/photos")
async def add_photos(photos: list[UploadFile] = File(...), user: CurrentUser = Depends(current_user),
                     engine: Engine = Depends(get_engine)) -> dict:
    return sellers.add_photos(engine, user, await read_photos(photos))


@router.delete("/place/photos/{photo_id}")
def delete_photo(photo_id: int, user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    return sellers.delete_photo(engine, user, photo_id)


@router.get("/bookings")
def seller_bookings(when: Literal["today", "upcoming", "current", "past"] | None = None,
                    user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    return sellers.seller_bookings(engine, user, when)


class AtIn(BaseModel):
    at: datetime | None = None


@router.post("/bookings/{booking_id}/arrived")
def arrived(booking_id: int, body: AtIn | None = None, user: CurrentUser = Depends(current_user),
            engine: Engine = Depends(get_engine)) -> dict:
    return sellers.mark_arrived(engine, user, booking_id, at=body.at if body else None)


@router.get("/earnings")
def earnings(period: Literal["day", "month"] = "day", user: CurrentUser = Depends(current_user),
             engine: Engine = Depends(get_engine)) -> dict:
    """Earnings per day (last 30 days) or per month (last 12 months), plus today / this month / all time."""
    return sellers.earnings(engine, user, period)
