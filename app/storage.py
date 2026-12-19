"""Ablage hochgeladener Dateien und Hilfsfunktionen für Tags."""

import hashlib
import re
import unicodedata
from pathlib import Path
from typing import BinaryIO

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import files_dir
from .models import IMAGE_EXTENSIONS, MODEL_EXTENSIONS, Tag


def safe_filename(name: str) -> str:
    """Nur den Dateinamen behalten und problematische Zeichen ersetzen (Umlaute bleiben)."""
    name = unicodedata.normalize("NFC", name.replace("\\", "/").split("/")[-1]).strip()
    name = re.sub(r"[^\w.\- ()+,]", "_", name)
    name = name.lstrip(".")
    return name or "datei"


def file_kind(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext in MODEL_EXTENSIONS:
        return "model"
    if ext in IMAGE_EXTENSIONS:
        return "image"
    return "other"


CHUNK = 1024 * 1024


def sha256_of(src: BinaryIO) -> str:
    """Prüfsumme eines Datei-Objekts; die Leseposition wird danach zurückgesetzt."""
    digest = hashlib.sha256()
    src.seek(0)
    while chunk := src.read(CHUNK):
        digest.update(chunk)
    src.seek(0)
    return digest.hexdigest()


def sha256_file(path: Path) -> str:
    with path.open("rb") as fh:
        return sha256_of(fh)


def store_file(model_id: int, filename: str, src: BinaryIO) -> tuple[str, int, str]:
    """Speichert die Datei unter files/<model_id>/; gibt (relativer Pfad, Größe, SHA-256) zurück."""
    target_dir = files_dir() / str(model_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = _free_target(target_dir, safe_filename(filename))
    digest = hashlib.sha256()
    with target.open("wb") as out:
        while chunk := src.read(CHUNK):
            digest.update(chunk)
            out.write(chunk)
    return str(target.relative_to(files_dir())), target.stat().st_size, digest.hexdigest()


def _free_target(target_dir: Path, name: str) -> Path:
    target = target_dir / name
    stem, suffix, n = target.stem, target.suffix, 1
    while target.exists():
        n += 1
        target = target_dir / f"{stem} ({n}){suffix}"
    return target


def move_stored_file(stored_path: str, model_id: int) -> str:
    """Verschiebt eine gespeicherte Datei in den Ordner eines anderen Modells."""
    src = absolute_path(stored_path)
    target_dir = files_dir() / str(model_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = _free_target(target_dir, src.name)
    src.replace(target)
    return str(target.relative_to(files_dir()))


def absolute_path(stored_path: str) -> Path:
    base = files_dir().resolve()
    path = (base / stored_path).resolve()
    if not path.is_relative_to(base):
        raise ValueError("Ungültiger Dateipfad")
    return path


def tag_key(name: str) -> str:
    """Vergleichsschlüssel für Tags: Unicode-normalisiert, klein geschrieben."""
    return " ".join(unicodedata.normalize("NFC", name).split()).lower()


def parse_tags(raw: str) -> list[str]:
    """'Autos, Mazda MX5 , autos' -> ['Autos', 'Mazda MX5'] (ohne Duplikate, Groß/klein egal)."""
    seen: dict[str, str] = {}
    for part in unicodedata.normalize("NFC", raw).split(","):
        name = " ".join(part.split())
        if name and tag_key(name) not in seen:
            seen[tag_key(name)] = name[:100]
    return list(seen.values())


def get_or_create_tags(session: Session, names: list[str]) -> list[Tag]:
    tags = []
    for name in names:
        key = tag_key(name)
        tag = session.scalar(select(Tag).where(Tag.key == key))
        if tag is None:
            tag = Tag(name=name, key=key)
            session.add(tag)
        tags.append(tag)
    return tags
