"""Regeln für den Ordner-Import: aus relativen Dateipfaden einen Import-Plan machen.

Grundregeln
- Jede 3D-Datei wird ein eigenes Modell. Dateien mit gleichem Namen (ohne Endung) im
  selben Ordner landen im selben Modell (z. B. teil.3mf + teil.stl + teil.jpg).
- "Bündel"-Ordner werden komplett zu *einem* Modell (inkl. Unterordner). Automatisch
  erkannt: Thingiverse-Downloads (Ordner mit Unterordner "files") und Printables-Downloads
  (Ordnername endet auf "_files"). Weitere Ordner können im Import-Dialog markiert werden.
- Ordnernamen werden zu Tags. Ordner, deren Name "zu drucken" enthält, setzen stattdessen
  den Status "zu drucken". Ordner, die nur aus Satzzeichen bestehen, werden ignoriert.
- Ordnernamen lassen sich vor dem Import umbenennen ("Sontiges = Sonstiges"); ein leerer
  neuer Name ("Ordner =") bedeutet: kein Tag.
- Andere Dateien (Bilder, PDF, Texte) ohne passendes Modell werden nicht importiert und
  in der Vorschau aufgelistet.
"""

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .storage import file_kind

IGNORED_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}
STATUS_FOLDER_RE = re.compile(r"zu\s*drucken", re.IGNORECASE)
THINGIVERSE_ID_RE = re.compile(r"\s+-\s+\d+$")


@dataclass
class PlannedModel:
    source_path: str
    title: str
    tags: list[str]
    status: str
    files: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "source_path": self.source_path,
            "title": self.title,
            "tags": self.tags,
            "status": self.status,
            "files": self.files,
        }


@dataclass
class ImportPlan:
    models: list[PlannedModel]
    skipped: list[str]
    folders: list[dict]  # [{"path": ..., "bundle": bool, "auto_bundle": bool}]

    def as_dict(self) -> dict:
        return {
            "models": [m.as_dict() for m in self.models],
            "skipped": self.skipped,
            "folders": self.folders,
        }


def parse_renames(text: str) -> dict[str, str]:
    """'Alt = Neu' pro Zeile -> {'alt': 'Neu'} (Schlüssel klein geschrieben)."""
    renames = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        old, new = line.split("=", 1)
        old = " ".join(old.split())
        if old:
            renames[old.lower()] = " ".join(new.split())
    return renames


def clean_title(name: str) -> str:
    """Dateiname/Ordnername zu einem lesbaren Titel ('Car+Trash+Bag' -> 'Car Trash Bag')."""
    name = name.replace("+", " ")
    name = re.sub(r"_files$", "", name)
    name = re.sub(r"-model$", "", name)
    name = THINGIVERSE_ID_RE.sub("", name)
    return " ".join(name.split()) or "Ohne Titel"


def thingiverse_url(source_path: str) -> str:
    """'Deko/Vase - 1234567' -> Link zur Thingiverse-Seite; leer, wenn der Ordner keine ID trägt.

    Nur Ordner (Bündel), keine einzelnen Dateien; kurze Zahlen ("Teil - 2") sind keine IDs.
    """
    match = re.search(r"\s-\s(\d{5,})$", PurePosixPath(source_path).name)
    return f"https://www.thingiverse.com/thing:{match.group(1)}" if match else ""


def _normalize(path: str) -> str | None:
    parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return None
    if parts[-1].lower() in IGNORED_NAMES or parts[-1].startswith("."):
        return None
    return "/".join(parts)


def _auto_bundles(dirs: set[str]) -> set[str]:
    bundles = set()
    for d in dirs:
        name = PurePosixPath(d).name
        if name.endswith("_files") or f"{d}/files" in dirs:
            bundles.add(d)
    return bundles


def _folder_meta(folders: list[str], renames: dict[str, str]) -> tuple[list[str], str]:
    tags, status = [], ""
    for folder in folders:
        if STATUS_FOLDER_RE.search(folder):
            status = "zu_drucken"
            continue
        name = renames.get(" ".join(folder.split()).lower(), folder)
        name = " ".join(name.split())
        if not name or not re.search(r"\w", name):
            continue
        if name.lower() not in (t.lower() for t in tags):
            tags.append(name)
    return tags, status


def plan_import(
    paths: list[str],
    *,
    strip_root: bool = True,
    bundles: list[str] | None = None,
    renames: dict[str, str] | None = None,
) -> ImportPlan:
    """Erstellt den Import-Plan.

    paths: relative Pfade wie vom Browser geliefert ("3D Modelle/Autos/x.3mf").
    strip_root: ersten Pfadteil (den gewählten Ordner selbst) entfernen.
    bundles: Ordner, die als ein Modell gelten (None = automatische Erkennung).
    """
    renames = renames or {}
    files: dict[str, str] = {}  # normalisierter Pfad -> Originalpfad
    for original in paths:
        norm = _normalize(original)
        if norm is None:
            continue
        if strip_root:
            if "/" not in norm:
                continue
            norm = norm.split("/", 1)[1]
        files[norm] = original

    dirs: set[str] = set()
    for p in files:
        parent = PurePosixPath(p).parent
        while str(parent) != ".":
            dirs.add(str(parent))
            parent = parent.parent

    auto = _auto_bundles(dirs)
    chosen = auto if bundles is None else {b.strip("/") for b in bundles} & dirs

    # Verschachtelte Bündel: nur das äußerste zählt.
    def bundle_of(path: str) -> str | None:
        parts = PurePosixPath(path).parts[:-1]
        for i in range(1, len(parts) + 1):
            candidate = "/".join(parts[:i])
            if candidate in chosen:
                return candidate
        return None

    bundle_models: dict[str, PlannedModel] = {}
    groups: dict[tuple[str, str], list[str]] = {}
    for p in sorted(files):
        bundle = bundle_of(p)
        if bundle:
            if bundle not in bundle_models:
                parents = list(PurePosixPath(bundle).parts[:-1])
                tags, status = _folder_meta(parents, renames)
                bundle_models[bundle] = PlannedModel(
                    source_path=bundle,
                    title=clean_title(PurePosixPath(bundle).name),
                    tags=tags,
                    status=status,
                )
            bundle_models[bundle].files.append(files[p])
            continue
        pp = PurePosixPath(p)
        groups.setdefault((str(pp.parent), pp.stem.lower()), []).append(p)

    models = list(bundle_models.values())
    skipped = []
    for (parent, _stem), group in groups.items():
        model_files = [p for p in group if file_kind(p) == "model"]
        if not model_files:
            skipped.extend(files[p] for p in group)
            continue
        primary = sorted(model_files, key=lambda p: (not p.lower().endswith(".3mf"), p))[0]
        folders = [] if parent == "." else list(PurePosixPath(parent).parts)
        tags, status = _folder_meta(folders, renames)
        models.append(
            PlannedModel(
                source_path=primary,
                title=clean_title(PurePosixPath(primary).stem),
                tags=tags,
                status=status,
                files=[files[p] for p in group],
            )
        )

    models.sort(key=lambda m: m.source_path.lower())
    folder_list = [
        {"path": d, "bundle": d in chosen, "auto_bundle": d in auto}
        for d in sorted(dirs, key=str.lower)
    ]
    return ImportPlan(models=models, skipped=sorted(skipped), folders=folder_list)
