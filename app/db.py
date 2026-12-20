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
    from .storage import absolute_path, sha256_file

    columns = {c["name"] for c in inspect(engine).get_columns("models")}
    file_columns = {c["name"] for c in inspect(engine).get_columns("files")}
    with engine.begin() as conn:
        if "sha256" not in file_columns:
            conn.execute(text("ALTER TABLE files ADD COLUMN sha256 VARCHAR(64)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_files_sha256 ON files (sha256)"))
        # Prüfsummen für bereits gespeicherte Dateien nachberechnen
        missing = conn.execute(text("SELECT id, stored_path FROM files WHERE sha256 IS NULL")).all()
        for file_id, stored_path in missing:
            try:
                digest = sha256_file(absolute_path(stored_path))
            except (OSError, ValueError):
                continue
            conn.execute(text("UPDATE files SET sha256 = :d WHERE id = :i"), {"d": digest, "i": file_id})
        if "private_owner_id" not in columns:
            conn.execute(text("ALTER TABLE models ADD COLUMN private_owner_id INTEGER REFERENCES users(id)"))
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_models_private_owner_id ON models (private_owner_id)")
            )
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


def open_session() -> Session:
    get_engine()
    return _SessionLocal()


def get_session() -> Iterator[Session]:
    with open_session() as session:
        yield session
