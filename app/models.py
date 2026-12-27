"""Datenmodell: Modelle (ein Druckobjekt), Dateien, Tags und Benutzer."""

import json
import re
import uuid
from datetime import date, datetime, timezone
from urllib.parse import urlsplit

from sqlalchemy import Boolean, Column, Date, DateTime, Float, ForeignKey, Integer, String, Table, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .colors import color_group


class Base(DeclarativeBase):
    pass


model_tags = Table(
    "model_tags",
    Base.metadata,
    Column("model_id", ForeignKey("models.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
)

STATUSES = {
    "": "–",
    "zu_drucken": "zu drucken",
    "gedruckt": "gedruckt",
}

# Ergebnis eines Drucks im Druckprotokoll
PRINT_RESULTS = {
    "gut": "gelungen",
    "mangel": "mit Mängeln",
    "fehl": "fehlgeschlagen",
}

# Rollen der Benutzer; jede darf auch alles, was die davor darf
ROLES = {
    "benutzer": "Benutzer",
    "producer": "Producer",
    "admin": "Admin",
}

TRASH_DAYS = 30

SOURCE_SITES = {
    "makerworld.com": "MakerWorld",
    "printables.com": "Printables",
    "thingiverse.com": "Thingiverse",
    "thangs.com": "Thangs",
    "cults3d.com": "Cults",
    "myminifactory.com": "MyMiniFactory",
}

MODEL_EXTENSIONS = {".stl", ".3mf", ".obj", ".step", ".stp", ".glb", ".gltf"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg"}


FILAMENT_RE = re.compile(
    r"^(PLA|PETG|PET|ABS|ASA|TPU|TPE|PA\d*|PC|PVA|PVB|HIPS|PP|PE|BVOH|PPS|PPA|PEEK|PEI|NYLON)([-+ ].*)?$"
)


def is_filament_name(name: str) -> bool:
    """Klingt wie ein Filamenttyp (PLA, PETG-CF, PLA+ …)?"""
    return bool(FILAMENT_RE.match(name.strip().upper()))


def join_filaments(names) -> str:
    """['pla', 'PETG', 'PLA'] -> 'PLA,PETG' (groß geschrieben, ohne Duplikate)."""
    seen: list[str] = []
    for name in names:
        name = " ".join(str(name).replace(",", " ").split()).upper()[:30]
        if name and name not in seen:
            seen.append(name)
    return ",".join(seen)[:200]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid.uuid4())


class Model(Base):
    __tablename__ = "models"

    # Nur intern (Fremdschlüssel, Ablageordner, Vorschaubilder); nach außen steht überall die UUID
    id: Mapped[int] = mapped_column(primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, index=True, default=new_uuid)
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(30), default="")
    # Herkunft beim Ordner-Import (relativer Pfad), verhindert doppelte Importe
    source_path: Mapped[str | None] = mapped_column(String(1000), unique=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # Gesetzt = privat: nur dieser Benutzer sieht das Modell
    private_owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True, default=None)
    # Filamenttypen, kommagetrennt ("PLA,PETG"); getrennt von den Tags
    filaments: Mapped[str] = mapped_column(String(200), default="")
    # Wer das Modell hinzugefügt hat; nur er und Admins dürfen es bearbeiten oder löschen.
    # Leer bei Altbeständen ohne bekannten Ersteller (dann nur Admins).
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True, default=None)
    # Von Hand gewähltes Vorschaubild; leer = automatisch. Mögliche Werte:
    # "file:<Datei-ID>" (Foto), "3mf:<Datei-ID>:<Bildname>" (Bild in der 3MF),
    # "ansicht:<Zeitstempel>" (gespeicherte 3D-Ansicht)
    cover: Mapped[str] = mapped_column(String(1000), default="", server_default="")

    # Woher das Modell stammt (Link zu MakerWorld, Printables, Thingiverse …) und unter welcher Lizenz
    source_url: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    license: Mapped[str] = mapped_column(String(200), default="", server_default="")
    # Gesetzt = im Papierkorb; wird nach TRASH_DAYS Tagen endgültig gelöscht
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, default=None)
    # Von Hand eingetragene Filamentmenge in Gramm; leer = aus den Dateien berechnet
    grams_manual: Mapped[float | None] = mapped_column(Float, default=None)

    files: Mapped[list["File"]] = relationship(
        back_populates="model", cascade="all, delete-orphan", order_by="File.filename"
    )
    tags: Mapped[list["Tag"]] = relationship(
        secondary=model_tags, back_populates="models", order_by="Tag.name"
    )
    created_by: Mapped["User | None"] = relationship(foreign_keys=[created_by_id], lazy="joined")
    prints: Mapped[list["Print"]] = relationship(
        back_populates="model", cascade="all, delete-orphan", order_by="Print.printed_on.desc(), Print.id.desc()"
    )
    jobs: Mapped[list["PrintJob"]] = relationship(
        back_populates="model", cascade="all, delete-orphan", order_by="PrintJob.id"
    )

    @property
    def source_name(self) -> str:
        """Kurzname der Quelle: bekannte Seiten mit Namen, sonst die Domain."""
        host = (urlsplit(self.source_url).hostname or "").removeprefix("www.")
        return SOURCE_SITES.get(host, host)

    @property
    def trash_days_left(self) -> int:
        """Volle Tage, bis das Modell im Papierkorb endgültig gelöscht wird."""
        deleted = self.deleted_at.replace(tzinfo=timezone.utc)  # SQLite liefert Zeiten ohne Zeitzone (UTC)
        return max(0, TRASH_DAYS - (_now() - deleted).days)

    @property
    def is_private(self) -> bool:
        return self.private_owner_id is not None

    @property
    def filament_list(self) -> list[str]:
        return [f for f in self.filaments.split(",") if f]

    @property
    def status_label(self) -> str:
        return STATUSES.get(self.status, self.status)

    @property
    def model_files(self) -> list["File"]:
        return [f for f in self.files if f.kind == "model"]

    @property
    def gram_files(self) -> list["File"]:
        """Dateien, deren Menge zählt: je Teil eine, bei teil.3mf + teil.stl die 3MF (hat die Einstellungen)."""
        parts: dict[str, File] = {}
        for f in self.model_files:
            stem, _, suffix = f.filename.lower().rpartition(".")
            if suffix == "3mf" or (suffix == "stl" and stem not in parts):
                parts[stem] = f
        return list(parts.values())

    @property
    def grams_total(self) -> float | None:
        """Berechnete Filamentmenge aller Teile; None, solange noch keine feststeht."""
        known = [f.grams for f in self.gram_files if f.grams]
        return sum(known) if known else None

    @property
    def file_types(self) -> list[str]:
        """Dateitypen der 3D-Dateien, z. B. ["3MF", "STL"] (für die Kacheln)."""
        types = {f.filename.rsplit(".", 1)[-1].upper() for f in self.model_files if "." in f.filename}
        return sorted(types)

    @property
    def is_collection(self) -> bool:
        """Mehr als ein 3D-Teil. Gleichnamige Dateien (teil.3mf + teil.stl) zählen als ein Teil."""
        stems = {f.filename.rsplit(".", 1)[0].lower() for f in self.model_files}
        return len(stems) > 1


class File(Base):
    __tablename__ = "files"

    id: Mapped[int] = mapped_column(primary_key=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("models.id", ondelete="CASCADE"))
    filename: Mapped[str] = mapped_column(String(300))
    stored_path: Mapped[str] = mapped_column(String(500))  # relativ zu files_dir()
    size: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(20), default="other")  # model | image | other
    sha256: Mapped[str | None] = mapped_column(String(64), index=True, default=None)
    # Filamentmenge und woher sie stammt: "" = noch nicht berechnet, "datei" = stand in der geslicten 3MF,
    # "orca" = mit OrcaSlicer geschätzt, "fehler" = nicht berechenbar, "speicher" = zu wenig Arbeitsspeicher
    grams: Mapped[float | None] = mapped_column(Float, default=None)
    grams_state: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # JSON aus slicing.Estimate.details(): je Filament, Einzelteile, Stützmaterial
    grams_details: Mapped[str] = mapped_column(Text, default="", server_default="")

    model: Mapped[Model] = relationship(back_populates="files")

    @property
    def estimate(self) -> dict:
        return json.loads(self.grams_details) if self.grams_details else {}

    @property
    def is_3mf(self) -> bool:
        return self.filename.lower().endswith(".3mf")


class Favorite(Base):
    """Favoriten gehören dem einzelnen Benutzer (user_id 0: Betrieb ohne Anmeldung)."""

    __tablename__ = "favorites"

    model_id: Mapped[int] = mapped_column(ForeignKey("models.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)


class Print(Base):
    """Ein Eintrag im Druckprotokoll."""

    __tablename__ = "prints"

    id: Mapped[int] = mapped_column(primary_key=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("models.id", ondelete="CASCADE"), index=True)
    # Wer gedruckt hat; leer ohne Anmeldung oder wenn der Benutzer gelöscht wurde
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True, default=None)
    printed_on: Mapped[date] = mapped_column(Date)
    result: Mapped[str] = mapped_column(String(20), default="gut")
    filament: Mapped[str] = mapped_column(String(200), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    photo_path: Mapped[str] = mapped_column(String(500), default="")  # relativ zu files_dir(), leer = kein Foto
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    # Leer, wenn nicht angegeben oder der Drucker gelöscht wurde
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="SET NULL"), index=True, default=None)

    model: Mapped[Model] = relationship(back_populates="prints")
    printer: Mapped["Printer | None"] = relationship(lazy="joined")
    user: Mapped["User | None"] = relationship(lazy="joined")
    usages: Mapped[list["SpoolUsage"]] = relationship(
        back_populates="entry", cascade="all, delete-orphan", order_by="SpoolUsage.id"
    )

    @property
    def result_label(self) -> str:
        return PRINT_RESULTS.get(self.result, self.result)


class Printer(Base):
    """Ein 3D-Drucker mit seiner Warteschlange aus Druckaufträgen. Er gehört dem Producer created_by."""

    __tablename__ = "printers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    type: Mapped[str] = mapped_column(String(100), default="")  # Hersteller und Modell, z. B. "Bambu Lab P1S"
    note: Mapped[str] = mapped_column(Text, default="")
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    created_by: Mapped["User | None"] = relationship(lazy="joined")
    jobs: Mapped[list["PrintJob"]] = relationship(
        back_populates="printer", order_by="PrintJob.position, PrintJob.id"
    )
    # Spulen, die der Drucker über den Filamentwechsler erreicht
    spools: Mapped[list["Spool"]] = relationship(back_populates="printer", order_by="Spool.id")


class PrintJob(Base):
    """Offener Druckauftrag. Er geht an einen Producer, der ihn auf einem seiner Drucker einplant.

    Ist er gedruckt, wird daraus ein Eintrag im Druckprotokoll (Print).
    """

    __tablename__ = "print_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Leer = neu, vom Producer noch nicht eingeplant
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="SET NULL"), index=True, default=None)
    model_id: Mapped[int] = mapped_column(ForeignKey("models.id", ondelete="CASCADE"), index=True)
    # Wer den Auftrag angelegt hat; leer ohne Anmeldung oder wenn der Benutzer gelöscht wurde
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True, default=None)
    # Wer den Auftrag drucken soll; leer ohne Anmeldung, dann kümmern sich die Admins
    producer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True, default=None)
    position: Mapped[int] = mapped_column(Integer, default=0)  # Reihenfolge je Drucker, kleinste zuerst
    note: Mapped[str] = mapped_column(Text, default="")
    # JSON-Liste der gewünschten Abweichungen von der Vorlage, siehe spool_match.Change; leer = wie Vorlage
    filament_changes: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    printer: Mapped[Printer | None] = relationship(back_populates="jobs")
    model: Mapped[Model] = relationship(back_populates="jobs")
    user: Mapped["User | None"] = relationship(foreign_keys=[user_id], lazy="joined")
    producer: Mapped["User | None"] = relationship(foreign_keys=[producer_id], lazy="joined")


class Spool(Base):
    """Eine Filamentspule im Lager. Sie gehört dem Producer created_by."""

    __tablename__ = "spools"

    id: Mapped[int] = mapped_column(primary_key=True)
    material: Mapped[str] = mapped_column(String(30))
    manufacturer: Mapped[str] = mapped_column(String(100), default="")
    color_name: Mapped[str] = mapped_column(String(100), default="")
    color: Mapped[str] = mapped_column(String(7), default="#808080")
    total_grams: Mapped[float] = mapped_column(Float, default=1000)  # Filament auf der vollen Spule
    # Ausgangsmenge, von der die eingetragenen Drucke abgehen (Rest = start_grams - Verbrauch)
    start_grams: Mapped[float] = mapped_column(Float, default=1000)
    note: Mapped[str] = mapped_column(Text, default="")
    price_per_kg: Mapped[float | None] = mapped_column(Float, default=None)  # in Euro, leer = unbekannt
    empty: Mapped[bool] = mapped_column(Boolean, default=False)
    # Neu und noch original verpackt; endet von selbst mit dem ersten eingetragenen Druck
    sealed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # Gesetzt = liegt im Filamentwechsler (AMS) dieses Druckers
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="SET NULL"), index=True, default=None)

    created_by: Mapped["User | None"] = relationship(lazy="joined")
    printer: Mapped["Printer | None"] = relationship(back_populates="spools")
    usages: Mapped[list["SpoolUsage"]] = relationship(back_populates="spool")

    @property
    def label(self) -> str:
        return " ".join(p for p in (self.manufacturer, self.material, self.color_name) if p)

    @property
    def used_grams(self) -> float:
        return sum(u.grams for u in self.usages)

    @property
    def remaining_grams(self) -> float:
        return max(0.0, self.start_grams - self.used_grams)

    @property
    def remaining_percent(self) -> int:
        return min(100, round(100 * self.remaining_grams / self.total_grams)) if self.total_grams else 0

    @property
    def almost_empty(self) -> bool:
        return not self.empty and self.remaining_grams < 100

    @property
    def color_group(self) -> str:
        return color_group(self.color)


class SpoolUsage(Base):
    """Verbrauch einer Spule bei einem Druck."""

    __tablename__ = "spool_usages"

    id: Mapped[int] = mapped_column(primary_key=True)
    print_id: Mapped[int] = mapped_column(ForeignKey("prints.id", ondelete="CASCADE"), index=True)
    # Leer, wenn die Spule gelöscht wurde; der Name bleibt dann im Druckprotokoll stehen
    spool_id: Mapped[int | None] = mapped_column(ForeignKey("spools.id", ondelete="SET NULL"), index=True, default=None)
    label: Mapped[str] = mapped_column(String(250), default="")
    grams: Mapped[float] = mapped_column(Float, default=0)

    entry: Mapped[Print] = relationship(back_populates="usages")
    spool: Mapped[Spool | None] = relationship(back_populates="usages")


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    key: Mapped[str] = mapped_column(String(100), unique=True)  # klein geschrieben, für Eindeutigkeit

    models: Mapped[list[Model]] = relationship(secondary=model_tags, back_populates="tags")


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(100))
    key: Mapped[str] = mapped_column(String(100), unique=True)  # klein geschrieben, für Eindeutigkeit
    # Wird auf den Seiten gezeigt; leer = Anmeldename
    display_name: Mapped[str] = mapped_column(String(100), default="", server_default="")
    # Steht bei Druckaufträgen; leer = Anzeigename. Nur für Producer und Admins
    producer_name: Mapped[str] = mapped_column(String(100), default="", server_default="")
    # Kennung des Profilbilds (siehe avatars.py); leer = keins
    avatar: Mapped[str] = mapped_column(String(32), default="", server_default="")
    # Eigene private Modelle in der Übersicht zeigen (eigene Einstellung unter „Mein Konto“)
    show_private: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    password_hash: Mapped[str] = mapped_column(String(300))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    # Verwaltet Drucker, Filamentlager und Druckaufträge; Admins dürfen das auch ohne diese Rolle
    is_producer: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    @property
    def name(self) -> str:
        return self.display_name or self.username

    @property
    def initials(self) -> str:
        """Steht ohne Profilbild im Kreis: 'Anna Muster' -> 'AM', 'anna' -> 'A'."""
        words = self.name.split()
        return "".join(word[0] for word in (words[:1] + words[1:][-1:])).upper()

    @property
    def producer_label(self) -> str:
        return self.producer_name or self.name

    @property
    def can_produce(self) -> bool:
        return self.is_admin or self.is_producer

    @property
    def role(self) -> str:
        return "admin" if self.is_admin else "producer" if self.is_producer else "benutzer"

    @property
    def role_label(self) -> str:
        return ROLES[self.role]
