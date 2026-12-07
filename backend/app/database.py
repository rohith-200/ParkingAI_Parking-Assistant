"""SQLAlchemy engine, session factory and Base."""
from collections.abc import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

engine = create_engine(
    get_settings().database_url,
    pool_pre_ping=True,   # survives MySQL dropping idle connections
    pool_recycle=3600,
    future=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency: one session per request, always closed."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def db_ping() -> tuple[bool, str]:
    """Return (ok, detail) without raising, for /health."""
    try:
        with engine.connect() as conn:
            version = conn.execute(text("SELECT VERSION()")).scalar()
        return True, f"MySQL {version}"
    except Exception as exc:  # noqa: BLE001 - health check must never crash
        return False, f"{type(exc).__name__}: {str(exc)[:160]}"


def get_engine():
    """FastAPI dependency for the engine, so tests can swap in the test database with
    app.dependency_overrides[get_engine] = lambda: test_engine."""
    return engine
