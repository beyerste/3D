"""Konfiguration über Umgebungsvariablen."""

import os
from pathlib import Path


def data_dir() -> Path:
    """Verzeichnis für Datenbank und hochgeladene Dateien (env: DATA_DIR)."""
    path = Path(os.environ.get("DATA_DIR", "data")).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def files_dir() -> Path:
    path = data_dir() / "files"
    path.mkdir(parents=True, exist_ok=True)
    return path


def database_url() -> str:
    return os.environ.get("DATABASE_URL", f"sqlite:///{data_dir() / 'db.sqlite3'}")
