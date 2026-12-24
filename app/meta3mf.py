"""Metadaten aus 3MF-Dateien (Bambu Studio, Orca, PrusaSlicer): Titel, Beschreibung,
Filamenttypen und eingebettete Bilder (Druckplatten, Fotos von MakerWorld)."""

import html
import json
import re
import zipfile
import zlib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

MAX_MODEL_HEAD = 512 * 1024  # Metadaten stehen am Anfang von 3D/3dmodel.model
MAX_CONFIG_BYTES = 5 * 1024 * 1024
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_DESCRIPTION = 20000

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_PLATE_RE = re.compile(r"^metadata/plate_(\d+)\.png$")
_PICTURE_DIRS = ("auxiliaries/model pictures/",)
_FILAMENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+\-. ]{0,29}$")


@dataclass
class Meta3MF:
    title: str = ""
    description: str = ""
    filaments: list[str] = field(default_factory=list)
    license: str = ""


# --- Beschreibung: HTML (MakerWorld) -> lesbarer Text -------------------------

_BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table", "tr", "figure", "blockquote"}
_SKIP_TAGS = {"script", "style", "boostme", "figcaption"}


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.bullet = False  # "• " vor dem ersten Text des Listenpunkts
        self.in_li = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self.skip += 1
        elif tag == "br":
            self.parts.append("\n")
        elif tag == "li":
            self.parts.append("\n")
            self.bullet = True
            self.in_li += 1
        elif tag in _BLOCK_TAGS and not self.in_li:
            self.parts.append("\n\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
        elif tag == "li":
            self.bullet = False
            self.in_li = max(0, self.in_li - 1)
        elif tag in _BLOCK_TAGS and not self.in_li:
            self.parts.append("\n\n")

    def handle_data(self, data):
        if self.skip:
            return
        if self.bullet:
            if not data.replace("\xa0", " ").replace("&nbsp;", " ").strip():
                return
            self.parts.append("• ")
            self.bullet = False
        self.parts.append(data)


# Was beim Lesen einer beschädigten oder ungewöhnlichen 3MF auftreten kann
ZIP_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError, OSError, KeyError, ValueError, RuntimeError)


def html_to_text(raw: str) -> str:
    """'<p>Hallo&amp;nbsp;<strong>Welt</strong></p>' -> 'Hallo Welt' (mit Absätzen)."""
    text = raw
    # MakerWorld speichert das HTML zusätzlich escaped ("&lt;p&gt;")
    if "<" not in text and "&lt;" in text:
        text = html.unescape(text)
    parser = _TextExtractor()
    parser.feed(text)
    parser.close()
    text = html.unescape("".join(parser.parts)).replace("\xa0", " ").replace("\r", "")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    text = re.sub(r"(?m)^(• .*)\n\n(?=• )", r"\1\n", text)
    return text[:MAX_DESCRIPTION]


def _clean_title(raw: str) -> str:
    text = html.unescape(raw)
    if "<" in text:
        text = html_to_text(text)
    return " ".join(text.split())[:300]


# --- Auslesen ---------------------------------------------------------------


def _names(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    return {info.filename.lower().lstrip("/"): info for info in zf.infolist() if not info.is_dir()}


def _read(zf: zipfile.ZipFile, info: zipfile.ZipInfo | None, limit: int = MAX_CONFIG_BYTES) -> str | None:
    if info is None or info.file_size > limit:
        return None
    return zf.read(info).decode("utf-8", "replace")


def _model_metadata(zf: zipfile.ZipFile, names: dict) -> dict[str, str]:
    info = names.get("3d/3dmodel.model")
    if info is None:
        return {}
    with zf.open(info) as fh:
        head = fh.read(MAX_MODEL_HEAD).decode("utf-8", "replace")
    head = head.split("<resources", 1)[0]
    result = {}
    for match in re.finditer(r'<metadata\s+name="([^"]+)"[^>]*>(.*?)</metadata>', head, re.S):
        name, value = match.group(1), match.group(2)
        if "<metadata" in value:  # kaputter Eintrag
            continue
        result.setdefault(name.lower(), html.unescape(value).strip())
    return result


def _used_extruders(zf: zipfile.ZipFile, names: dict) -> set[int] | None:
    """Welche Filament-Slots die Objekte nutzen (Bambu/Orca: model_settings.config)."""
    text = _read(zf, names.get("metadata/model_settings.config"))
    if not text:
        return None
    used: set[int] = set()
    for obj in re.findall(r"<object\b.*?</object>", text, re.S):
        values = re.findall(r'key="extruder"\s+value="(\d+)"', obj)
        used.update(int(v) for v in values if int(v) > 0)
        # Objekt ohne eigene Zuordnung druckt mit Slot 1
        head = obj.split("<part", 1)[0]
        if not re.search(r'key="extruder"', head):
            used.add(1)
    return used or {1}


def _unique(types: list[str]) -> list[str]:
    seen: dict[str, str] = {}
    for t in types:
        t = " ".join(t.split())
        if t and _FILAMENT_RE.match(t) and t.upper() not in seen:
            seen[t.upper()] = t.upper()
    return list(seen.values())


def _filaments(zf: zipfile.ZipFile, names: dict) -> list[str]:
    # Geslicete Datei: tatsächlich verbrauchte Filamente
    sliced = _read(zf, names.get("metadata/slice_info.config"))
    if sliced:
        types = re.findall(r'<filament\b[^>]*\btype="([^"]+)"', sliced)
        if types:
            return _unique(types)
    # Bambu Studio / Orca: Projekteinstellungen + genutzte Slots
    project = _read(zf, names.get("metadata/project_settings.config"))
    if project:
        try:
            settings = json.loads(project)
        except ValueError:
            settings = {}
        types = settings.get("filament_type") if isinstance(settings, dict) else None
        if isinstance(types, list) and types:
            used = _used_extruders(zf, names)
            if used:
                picked = [types[i - 1] for i in sorted(used) if 0 < i <= len(types)]
                types = picked or types[:1]
            return _unique([str(t) for t in types])
    # PrusaSlicer
    prusa = _read(zf, names.get("metadata/slic3r_pe.config"))
    if prusa:
        match = re.search(r"^;\s*filament_type\s*=\s*(.+)$", prusa, re.M)
        if match:
            return _unique(match.group(1).split(";"))
    return []


@dataclass
class SlicedPlate:
    """Vom Slicer berechnete Werte einer Druckplatte."""

    index: int
    seconds: int = 0
    grams: float = 0.0
    filaments: list[dict] = field(default_factory=list)  # [{"type": "PLA", "color": "#FF0000", "grams": 12.3}]


def _number(raw: str | None) -> float:
    try:
        value = float(raw or 0)
    except ValueError:
        return 0.0
    return value if 0 <= value < 1e7 else 0.0  # verwirft auch nan und inf


def _attributes(tag: str) -> dict[str, str]:
    return {k: html.unescape(v) for k, v in re.findall(r'([\w-]+)="([^"]*)"', tag)}


def read_3mf_slices(path: Path) -> list[SlicedPlate]:
    """Druckzeit und Filamentverbrauch je Platte; leer, wenn die Datei ohne Slicing gespeichert wurde."""
    try:
        with zipfile.ZipFile(path) as zf:
            text = _read(zf, _names(zf).get("metadata/slice_info.config"))
    except ZIP_ERRORS:
        return []
    plates = []
    for block in re.findall(r"<plate>.*?</plate>", text or "", re.S):
        values = {}
        for tag in re.findall(r"<metadata\b[^>]*>", block):
            attrs = _attributes(tag)
            values[attrs.get("key", "")] = attrs.get("value", "")
        filaments = []
        for tag in re.findall(r"<filament\b[^>]*>", block):
            attrs = _attributes(tag)
            color = attrs.get("color", "")[:7]
            filaments.append({
                "type": attrs.get("type", "").upper()[:30],
                "color": color if re.fullmatch(r"#[0-9A-Fa-f]{6}", color) else "",
                "grams": _number(attrs.get("used_g")),
            })
        plate = SlicedPlate(
            index=int(_number(values.get("index"))) or len(plates) + 1,
            seconds=int(_number(values.get("prediction"))),
            grams=_number(values.get("weight")) or sum(f["grams"] for f in filaments),
            filaments=filaments,
        )
        if plate.seconds or plate.grams:
            plates.append(plate)
    return plates


def read_3mf_meta(path: Path) -> Meta3MF:
    """Titel, Beschreibung und Filamenttypen; leere Werte, wenn nichts zu finden ist."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = _names(zf)
            meta = _model_metadata(zf, names)
            return Meta3MF(
                title=_clean_title(meta.get("title", "")),
                description=html_to_text(meta.get("description", "")),
                filaments=_filaments(zf, names),
                license=_clean_title(meta.get("license", ""))[:200],
            )
    except ZIP_ERRORS:
        return Meta3MF()


# --- Eingebettete Bilder -----------------------------------------------------


def list_3mf_images(path: Path) -> list[dict]:
    """Druckplatten-Bilder und Fotos aus der 3MF: [{"name": ..., "label": ...}]."""
    try:
        with zipfile.ZipFile(path) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir() and 0 < i.file_size <= MAX_IMAGE_BYTES]
    except ZIP_ERRORS:
        return []
    plates, photos = [], []
    for info in infos:
        lower = info.filename.lower().lstrip("/")
        match = _PLATE_RE.match(lower)
        if match:
            plates.append((int(match.group(1)), info.filename))
        elif lower.startswith(_PICTURE_DIRS) and PurePosixPath(lower).suffix in IMAGE_TYPES:
            photos.append(info.filename)
    result = [{"name": name, "label": f"Platte {n}"} for n, name in sorted(plates)]
    result += [{"name": name, "label": "Foto"} for name in sorted(photos)]
    return result


def read_3mf_image(path: Path, name: str) -> tuple[bytes, str] | None:
    """Ein Bild aus list_3mf_images lesen (andere Einträge werden nicht herausgegeben)."""
    if name not in {img["name"] for img in list_3mf_images(path)}:
        return None
    media_type = IMAGE_TYPES.get(PurePosixPath(name.lower()).suffix)
    if media_type is None:
        return None
    try:
        with zipfile.ZipFile(path) as zf:
            return zf.read(name), media_type
    except ZIP_ERRORS:
        return None
