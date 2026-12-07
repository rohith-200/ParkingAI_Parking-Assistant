"""Passwords (bcrypt), tokens (JWT, HS256) and FastAPI dependencies for the current user.

The app sends `Authorization: Bearer <token>` on every request after login.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import bcrypt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.config import get_settings
from app.database import get_engine

ALGORITHM = "HS256"
bearer = HTTPBearer(auto_error=False)


@dataclass
class CurrentUser:
    id: int
    name: str
    email: str
    role: str

    @property
    def is_admin(self) -> bool:
        admins = {e.strip().lower() for e in get_settings().admin_emails.split(",") if e.strip()}
        return self.email.lower() in admins

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "email": self.email, "is_admin": self.is_admin}


# ------------------------------------------------------------------ passwords
def hash_password(password: str) -> str:
    # bcrypt only uses the first 72 bytes; cut explicitly so long passwords don't raise
    return bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode()[:72], hashed.encode())
    except ValueError:
        return False


# ------------------------------------------------------------------ tokens
def create_token(user_id: int, role: str) -> str:
    s = get_settings()
    exp = datetime.now(timezone.utc) + timedelta(minutes=s.jwt_expire_minutes)
    return jwt.encode({"sub": str(user_id), "role": role, "exp": exp}, s.jwt_secret, algorithm=ALGORITHM)


def decode_token(token: str) -> int | None:
    try:
        payload = jwt.decode(token, get_settings().jwt_secret, algorithms=[ALGORITHM])
        return int(payload["sub"])
    except (JWTError, KeyError, ValueError):
        return None


def load_user(engine: Engine, user_id: int) -> CurrentUser | None:
    with engine.connect() as c:
        r = c.execute(text("SELECT id, name, email, role FROM users WHERE id = :id"), {"id": user_id}).mappings().first()
    return CurrentUser(**r) if r else None


# ------------------------------------------------------------------ dependencies
def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"})


def current_user(creds: HTTPAuthorizationCredentials | None = Depends(bearer),
                 engine: Engine = Depends(get_engine)) -> CurrentUser:
    if creds is None:
        raise _unauthorized("Log in first (missing Bearer token)")
    uid = decode_token(creds.credentials)
    user = load_user(engine, uid) if uid else None
    if user is None:
        raise _unauthorized("Invalid or expired token, log in again")
    return user


def optional_user(creds: HTTPAuthorizationCredentials | None = Depends(bearer),
                  engine: Engine = Depends(get_engine)) -> CurrentUser | None:
    if creds is None:
        return None
    uid = decode_token(creds.credentials)
    return load_user(engine, uid) if uid else None


def require_admin(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admins only (ADMIN_EMAILS in .env)")
    return user
