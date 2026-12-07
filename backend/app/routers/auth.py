"""Accounts, driver profile (bio + vehicle), payment method labels, customer support."""
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from app.database import get_engine
from app.security import CurrentUser, create_token, current_user, hash_password, verify_password
from app.services.slots import now_naive

router = APIRouter(tags=["account"])


def _email(v: str) -> str:
    v = v.strip().lower()
    if "@" not in v or "." not in v.split("@")[-1]:
        raise ValueError("not a valid email address")
    return v


class RegisterIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, examples=["Rohith"])
    email: str = Field(..., max_length=255, examples=["rohith@example.com"])
    password: str = Field(..., min_length=6, max_length=128, examples=["secret123"])
    phone: str | None = Field(None, max_length=30)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return _email(v)


class LoginIn(BaseModel):
    email: str
    password: str


class ProfilePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    phone: str | None = Field(None, max_length=30)
    vehicle_make: str | None = Field(None, max_length=50, examples=["Toyota"])
    vehicle_model: str | None = Field(None, max_length=50, examples=["Camry"])
    vehicle_color: str | None = Field(None, max_length=30, examples=["Red"])
    license_plate: str | None = Field(None, max_length=15, examples=["8ABC123"])

    @field_validator("license_plate")
    @classmethod
    def plate(cls, v: str | None) -> str | None:
        return v.strip().upper() if v else v


class PaymentMethodIn(BaseModel):
    """Display label only. Never send a full card number: only brand + last 4 digits are stored."""
    brand: Literal["visa", "mastercard", "amex", "discover", "other"]
    last4: str = Field(..., examples=["4242"])
    label: str | None = Field(None, max_length=60, examples=["Personal card"])

    @field_validator("last4")
    @classmethod
    def four_digits(cls, v: str) -> str:
        if not re.fullmatch(r"\d{4}", v or ""):
            raise ValueError("last4 must be exactly 4 digits")
        return v


def _auth(user: CurrentUser) -> dict:
    return {"token": create_token(user.id, user.role), "token_type": "bearer", "user": user.public()}


def _profile(engine: Engine, user: CurrentUser) -> dict:
    with engine.connect() as c:
        u = c.execute(text("""SELECT id, name, email, phone, vehicle_make, vehicle_model, vehicle_color, license_plate,
                              created_at FROM users WHERE id = :id"""), {"id": user.id}).mappings().one()
        seller = c.execute(text("SELECT status FROM seller_applications WHERE user_id = :u ORDER BY id DESC LIMIT 1"),
                           {"u": user.id}).scalar()
        counts = c.execute(text("""SELECT COUNT(*) AS bookings,
                                   (SELECT COUNT(*) FROM parking_slots WHERE reporter_id = :u) AS spots_shared
                                   FROM bookings WHERE driver_id = :u AND status <> 'cancelled'"""),
                           {"u": user.id}).mappings().one()
    out = dict(u)
    out["member_since"] = u["created_at"].strftime("%b %Y")
    out.pop("created_at")
    out.update({"is_admin": user.is_admin, "seller_status": seller or "none",
                "bookings_count": counts["bookings"], "spots_shared": counts["spots_shared"]})
    return out


# ------------------------------------------------------------------ auth
@router.post("/auth/register", status_code=201)
def register(body: RegisterIn, engine: Engine = Depends(get_engine)) -> dict:
    try:
        with engine.begin() as c:
            uid = c.execute(text("INSERT INTO users (name, email, password_hash, phone) VALUES (:n, :e, :p, :ph)"),
                            {"n": body.name.strip(), "e": body.email, "p": hash_password(body.password),
                             "ph": body.phone}).lastrowid
    except IntegrityError:
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists")
    return _auth(CurrentUser(id=uid, name=body.name.strip(), email=body.email, role="driver"))


@router.post("/auth/login")
def login(body: LoginIn, engine: Engine = Depends(get_engine)) -> dict:
    with engine.connect() as c:
        r = c.execute(text("SELECT id, name, email, role, password_hash FROM users WHERE email = :e"),
                      {"e": body.email.strip().lower()}).mappings().first()
    if not r or not verify_password(body.password, r["password_hash"]):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong email or password")
    return _auth(CurrentUser(id=r["id"], name=r["name"], email=r["email"], role=r["role"]))


# ------------------------------------------------------------------ profile
@router.get("/users/me")
def me(user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    return _profile(engine, user)


@router.patch("/users/me")
def update_me(body: ProfilePatch, user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    sets = body.model_dump(exclude_unset=True)
    if sets:
        with engine.begin() as c:
            c.execute(text(f"UPDATE users SET {', '.join(f'{k} = :{k}' for k in sets)} WHERE id = :id"),
                      {**sets, "id": user.id})
    return _profile(engine, user)


# ------------------------------------------------------------------ payment methods (labels only)
def _methods(engine: Engine, user_id: int) -> list[dict]:
    with engine.connect() as c:
        rows = c.execute(text("SELECT id, brand, last4, label, is_default FROM payment_methods WHERE user_id = :u "
                              "ORDER BY is_default DESC, id"), {"u": user_id}).mappings().all()
    return [{**dict(r), "is_default": bool(r["is_default"]),
             "display": f"{r['brand'].title()} ending {r['last4']}" + (f" ({r['label']})" if r["label"] else "")}
            for r in rows]


@router.get("/users/me/payment-methods")
def list_methods(user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    return {"methods": _methods(engine, user.id), "default_when_none": "Pay at location",
            "note": "Payments are made at the parking place. Saved cards are labels only."}


@router.post("/users/me/payment-methods", status_code=201)
def add_method(body: PaymentMethodIn, user: CurrentUser = Depends(current_user),
               engine: Engine = Depends(get_engine)) -> dict:
    with engine.begin() as c:
        first = c.execute(text("SELECT COUNT(*) FROM payment_methods WHERE user_id = :u"), {"u": user.id}).scalar() == 0
        c.execute(text("""INSERT INTO payment_methods (user_id, brand, last4, label, is_default, created_at)
                          VALUES (:u, :b, :l4, :lab, :d, :now)"""),
                  {"u": user.id, "b": body.brand, "l4": body.last4, "lab": body.label, "d": int(first), "now": now_naive()})
    return {"methods": _methods(engine, user.id)}


@router.post("/users/me/payment-methods/{method_id}/default")
def set_default(method_id: int, user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    with engine.begin() as c:
        if not c.execute(text("SELECT 1 FROM payment_methods WHERE id = :id AND user_id = :u"),
                         {"id": method_id, "u": user.id}).first():
            raise HTTPException(404, "Payment method not found")
        c.execute(text("UPDATE payment_methods SET is_default = (id = :id) WHERE user_id = :u"),
                  {"id": method_id, "u": user.id})
    return {"methods": _methods(engine, user.id)}


@router.delete("/users/me/payment-methods/{method_id}")
def delete_method(method_id: int, user: CurrentUser = Depends(current_user), engine: Engine = Depends(get_engine)) -> dict:
    with engine.begin() as c:
        if not c.execute(text("DELETE FROM payment_methods WHERE id = :id AND user_id = :u"),
                         {"id": method_id, "u": user.id}).rowcount:
            raise HTTPException(404, "Payment method not found")
        c.execute(text("""UPDATE payment_methods SET is_default = 1 WHERE user_id = :u AND id =
                          (SELECT id FROM (SELECT MIN(id) id FROM payment_methods WHERE user_id = :u) t)
                          AND NOT EXISTS (SELECT 1 FROM (SELECT id FROM payment_methods WHERE user_id = :u AND is_default = 1) d)"""),
                  {"u": user.id})
    return {"methods": _methods(engine, user.id)}


# ------------------------------------------------------------------ support
@router.get("/support")
def support() -> dict:
    return {
        "email": "support@parkingai.app",
        "hours": "Mon-Fri 9 AM-6 PM",
        "faq": [
            {"q": "How sure is \"Can I park here?\"",
             "a": "It uses official San Francisco data and, if you add one, your photo. Signs and temporary rules can "
                  "differ, so always check the posted signs and curb paint."},
            {"q": "Why can't I cancel a booking that has started?",
             "a": "Once your time has started the space is held for you. You can still change the end time."},
            {"q": "How do I pay?", "a": "Pay at the parking place. Saved cards are labels only for now."},
            {"q": "How long are shared street spots shown?",
             "a": "20 minutes after they were shared or last confirmed free."},
            {"q": "How do I rent out my parking?",
             "a": "Open Seller console in the menu and set up your place. We review it before it goes live."},
        ],
    }
