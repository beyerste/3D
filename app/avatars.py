"""Profilbilder der Benutzer, abgelegt unter files/avatars/<Kennung>.jpg."""

import secrets
from pathlib import Path

from .config import files_dir

JPEG_SIGNATURE = b"\xff\xd8\xff"
MAX_AVATAR_BYTES = 2 * 1024 * 1024


def avatar_path(token: str) -> Path:
    return files_dir() / "avatars" / f"{token}.jpg"


def save_avatar(data: bytes) -> str:
    """Speichert das im Browser zugeschnittene JPEG; jede Fassung bekommt eine neue Kennung."""
    if not data.startswith(JPEG_SIGNATURE) or len(data) > MAX_AVATAR_BYTES:
        raise ValueError("Kein gültiges JPEG")
    token = secrets.token_hex(8)
    path = avatar_path(token)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return token


def delete_avatar(token: str) -> None:
    if token:
        avatar_path(token).unlink(missing_ok=True)
