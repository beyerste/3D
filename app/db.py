from collections.abc import Iterator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from .config import database_url
from .models import Base

_engine = None
_SessionLocal = None


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        url = database_url()
        kwargs = {"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {}
        _engine = create_engine(url, **kwargs)
        if url.startswith("sqlite"):
            @event.listens_for(_engine, "connect")
            def _fk_on(dbapi_conn, _):
                dbapi_conn.execute("PRAGMA foreign_keys=ON")
        Base.metadata.create_all(_engine)
        _migrate(_engine)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def _migrate(engine) -> None:
    """Kleine Schema-Ergänzungen für bestehende Datenbanken."""
    columns = {c["name"] for c in inspect(engine).get_columns("models")}
    with engine.begin() as conn:
        if "source_path" not in columns:
            conn.execute(text("ALTER TABLE models ADD COLUMN source_path VARCHAR(1000)"))
            conn.execute(
                text("CREATE UNIQUE INDEX IF NOT EXISTS ix_models_source_path ON models (source_path)")
            )


def reset_engine() -> None:
    """Nur für Tests: Engine neu aufbauen (z. B. nach Wechsel von DATA_DIR)."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def get_session() -> Iterator[Session]:
    get_engine()
    with _SessionLocal() as session:
        yield session
