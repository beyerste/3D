"""Vorschaubilder: aus 3MF-Dateien auslesen oder vom Browser gerenderte Bilder speichern."""

import zipfile
from pathlib import Path

from .config import files_dir

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_THUMBNAIL_BYTES = 5 * 1024 * 1024

# Reihenfolge: Bambu/Orca-Plattenbild, 3MF-Standard, PrusaSlicer
_3MF_CANDIDATES = (
    "metadata/plate_1.png",
    "metadata/thumbnail.png",
    "auxiliaries/.thumbnails/thumbnail_middle.png",
    "auxiliaries/.thumbnails/thumbnail_3mf.png",
)


def thumbnail_path(model_id: int) -> Path:
    path = files_dir() / "thumbs"
    path.mkdir(parents=True, exist_ok=True)
    return path / f"{model_id}.png"


def has_thumbnail(model_id: int) -> bool:
    return thumbnail_path(model_id).is_file()


def thumbnail_ids() -> set[int]:
    folder = files_dir() / "thumbs"
    if not folder.is_dir():
        return set()
    return {int(p.stem) for p in folder.glob("*.png") if p.stem.isdigit()}


def extract_3mf_thumbnail(path: Path) -> bytes | None:
    """Liest das eingebettete Vorschaubild einer 3MF-Datei (falls vorhanden)."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = {info.filename.lower().lstrip("/"): info for info in zf.infolist()}
            for candidate in _3MF_CANDIDATES:
                info = names.get(candidate)
                if info and 0 < info.file_size <= MAX_THUMBNAIL_BYTES:
                    data = zf.read(info)
                    if data.startswith(PNG_SIGNATURE):
                        return data
    except (zipfile.BadZipFile, OSError, KeyError):
        return None
    return None


def save_thumbnail(model_id: int, data: bytes) -> None:
    if not data.startswith(PNG_SIGNATURE) or len(data) > MAX_THUMBNAIL_BYTES:
        raise ValueError("Kein gültiges PNG")
    target = thumbnail_path(model_id)
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(target)


def delete_thumbnail(model_id: int) -> None:
    thumbnail_path(model_id).unlink(missing_ok=True)
