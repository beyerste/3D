from collections.abc import Iterator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from .config import database_url
from .models import Base, PrintJob, new_uuid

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
        _migrate_print_jobs(_engine)
        Base.metadata.create_all(_engine)
        _migrate(_engine)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def _migrate_print_jobs(engine) -> None:
    """Druckaufträge ohne Drucker erlauben. SQLite kann NOT NULL nur entfernen, indem die Tabelle neu entsteht."""
    if not inspect(engine).has_table("print_jobs"):
        return
    old = [c["name"] for c in inspect(engine).get_columns("print_jobs")]
    if "filament_changes" in old:
        return
    indexes = [i["name"] for i in inspect(engine).get_indexes("print_jobs")]
    with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            # Sonst liefen die folgenden Befehle einzeln, und ein Abbruch dazwischen ließe die Aufträge verschwinden
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        for name in indexes:
            conn.execute(text(f"DROP INDEX {name}"))
        conn.execute(text("ALTER TABLE print_jobs RENAME TO print_jobs_alt"))
        PrintJob.__table__.create(conn)
        columns = ", ".join(old)
        conn.execute(text(f"INSERT INTO print_jobs ({columns}) SELECT {columns} FROM print_jobs_alt"))
        conn.execute(text("DROP TABLE print_jobs_alt"))
        # Bisher gehörten Aufträge zu einem Drucker, zuständig war also dessen Besitzer
        conn.execute(text(
            "UPDATE print_jobs SET producer_id = (SELECT created_by_id FROM printers WHERE printers.id = printer_id)"
        ))


def _migrate(engine) -> None:
    """Kleine Schema-Ergänzungen für bestehende Datenbanken."""
    from .storage import absolute_path, sha256_file

    columns = {c["name"] for c in inspect(engine).get_columns("models")}
    file_columns = {c["name"] for c in inspect(engine).get_columns("files")}
    spool_columns = {c["name"] for c in inspect(engine).get_columns("spools")}
    print_columns = {c["name"] for c in inspect(engine).get_columns("prints")}
    user_columns = {c["name"] for c in inspect(engine).get_columns("users")}
    with engine.begin() as conn:
        if "is_producer" not in user_columns:
            conn.execute(text("ALTER TABLE users ADD COLUMN is_producer BOOLEAN NOT NULL DEFAULT 0"))
            # Wer schon Drucker angelegt hat, verwaltet sie weiter
            conn.execute(text(
                "UPDATE users SET is_producer = 1 WHERE NOT is_admin AND id IN (SELECT created_by_id FROM printers)"
            ))
        if "display_name" not in user_columns:
            conn.execute(text("ALTER TABLE users ADD COLUMN display_name VARCHAR(100) NOT NULL DEFAULT ''"))
        if "producer_name" not in user_columns:
            conn.execute(text("ALTER TABLE users ADD COLUMN producer_name VARCHAR(100) NOT NULL DEFAULT ''"))
        if "avatar" not in user_columns:
            conn.execute(text("ALTER TABLE users ADD COLUMN avatar VARCHAR(32) NOT NULL DEFAULT ''"))
        if "show_private" not in user_columns:
            conn.execute(text("ALTER TABLE users ADD COLUMN show_private BOOLEAN NOT NULL DEFAULT 1"))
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
        if "uuid" not in columns:
            conn.execute(text("ALTER TABLE models ADD COLUMN uuid VARCHAR(36)"))
        # Bei jedem Start, damit auch nach einem Abbruch oder einer zwischenzeitlich älteren Version keine fehlt
        for (model_id,) in conn.execute(text("SELECT id FROM models WHERE uuid IS NULL")).all():
            conn.execute(text("UPDATE models SET uuid = :u WHERE id = :i"), {"u": new_uuid(), "i": model_id})
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_models_uuid ON models (uuid)"))
        if "private_owner_id" not in columns:
            conn.execute(text("ALTER TABLE models ADD COLUMN private_owner_id INTEGER REFERENCES users(id)"))
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_models_private_owner_id ON models (private_owner_id)")
            )
        if "filaments" not in columns:
            conn.execute(text("ALTER TABLE models ADD COLUMN filaments VARCHAR(200) NOT NULL DEFAULT ''"))
            _move_filament_tags(conn)
        if "created_by_id" not in columns:
            conn.execute(text("ALTER TABLE models ADD COLUMN created_by_id INTEGER REFERENCES users(id)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_models_created_by_id ON models (created_by_id)"))
            # Private Modelle hat ihr Besitzer hinzugefügt; bei den übrigen ist der Ersteller unbekannt (nur Admins).
            conn.execute(text("UPDATE models SET created_by_id = private_owner_id WHERE private_owner_id IS NOT NULL"))
        if "cover" not in columns:
            conn.execute(text("ALTER TABLE models ADD COLUMN cover VARCHAR(1000) NOT NULL DEFAULT ''"))
        if "grams_manual" not in columns:
            conn.execute(text("ALTER TABLE models ADD COLUMN grams_manual FLOAT"))
        if "grams" not in file_columns:
            conn.execute(text("ALTER TABLE files ADD COLUMN grams FLOAT"))
        if "grams_state" not in file_columns:
            conn.execute(text("ALTER TABLE files ADD COLUMN grams_state VARCHAR(20) NOT NULL DEFAULT ''"))
        if "grams_details" not in file_columns:
            conn.execute(text("ALTER TABLE files ADD COLUMN grams_details TEXT NOT NULL DEFAULT ''"))
            # Bereits berechnete Dateien noch einmal rechnen; die bisherige Menge bleibt so lange stehen
            conn.execute(text("UPDATE files SET grams_state = '' WHERE grams_state IN ('orca', 'datei')"))
        if "price_per_kg" not in spool_columns:
            conn.execute(text("ALTER TABLE spools ADD COLUMN price_per_kg FLOAT"))
        if "sealed" not in spool_columns:
            conn.execute(text("ALTER TABLE spools ADD COLUMN sealed BOOLEAN NOT NULL DEFAULT 0"))
        for table, existing in (("prints", print_columns), ("spools", spool_columns)):
            if "printer_id" not in existing:
                conn.execute(text(
                    f"ALTER TABLE {table} ADD COLUMN printer_id INTEGER REFERENCES printers(id) ON DELETE SET NULL"
                ))
                conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_printer_id ON {table} (printer_id)"))
        # Spulen gehören einem Producer: im Filamentwechsler dem Besitzer des Druckers, sonst wer sie angelegt hat.
        # Darf der nicht (mehr) drucken, kümmern sich die Admins.
        conn.execute(text(
            "UPDATE spools SET created_by_id = (SELECT created_by_id FROM printers WHERE printers.id = printer_id)"
            " WHERE printer_id IN (SELECT id FROM printers WHERE created_by_id IS NOT NULL)"
        ))
        conn.execute(text(
            "UPDATE spools SET created_by_id = NULL"
            " WHERE created_by_id IN (SELECT id FROM users WHERE NOT is_admin AND NOT is_producer)"
        ))
        if "license" not in columns:
            conn.execute(text("ALTER TABLE models ADD COLUMN license VARCHAR(200) NOT NULL DEFAULT ''"))
        if "source_url" not in columns:
            conn.execute(text("ALTER TABLE models ADD COLUMN source_url VARCHAR(1000) NOT NULL DEFAULT ''"))
            if "source_path" in columns:
                _add_thingiverse_links(conn)
        if "deleted_at" not in columns:
            conn.execute(text("ALTER TABLE models ADD COLUMN deleted_at DATETIME"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_models_deleted_at ON models (deleted_at)"))
        if "source_path" not in columns:
            conn.execute(text("ALTER TABLE models ADD COLUMN source_path VARCHAR(1000)"))
            conn.execute(
                text("CREATE UNIQUE INDEX IF NOT EXISTS ix_models_source_path ON models (source_path)")
            )


def _add_thingiverse_links(conn) -> None:
    """Importierte Thingiverse-Ordner ("Name - 1234567") mit ihrer Seite verlinken."""
    from .importer import thingiverse_url

    rows = conn.execute(text("SELECT id, source_path FROM models WHERE source_path IS NOT NULL")).all()
    for model_id, source_path in rows:
        url = thingiverse_url(source_path)
        if url:
            conn.execute(text("UPDATE models SET source_url = :u WHERE id = :i"), {"u": url, "i": model_id})


def _move_filament_tags(conn) -> None:
    """Bisher als Tag gespeicherte Filamenttypen (PLA, PETG …) ins eigene Feld umziehen."""
    from .models import is_filament_name, join_filaments

    tags = [(i, n) for i, n in conn.execute(text("SELECT id, name FROM tags")).all() if is_filament_name(n)]
    for tag_id, name in tags:
        rows = conn.execute(text("SELECT model_id FROM model_tags WHERE tag_id = :t"), {"t": tag_id}).all()
        for (model_id,) in rows:
            current = conn.execute(text("SELECT filaments FROM models WHERE id = :m"), {"m": model_id}).scalar() or ""
            value = join_filaments([*current.split(","), name])
            conn.execute(text("UPDATE models SET filaments = :f WHERE id = :m"), {"f": value, "m": model_id})
        conn.execute(text("DELETE FROM model_tags WHERE tag_id = :t"), {"t": tag_id})
        conn.execute(text("DELETE FROM tags WHERE id = :t"), {"t": tag_id})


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
