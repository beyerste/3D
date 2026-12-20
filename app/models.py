"""Datenmodell: Modelle (ein Druckobjekt), Dateien, Tags und Benutzer."""

from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Table, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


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

MODEL_EXTENSIONS = {".stl", ".3mf", ".obj", ".step", ".stp", ".glb", ".gltf"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Model(Base):
    __tablename__ = "models"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(30), default="")
    # Herkunft beim Ordner-Import (relativer Pfad), verhindert doppelte Importe
    source_path: Mapped[str | None] = mapped_column(String(1000), unique=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # Gesetzt = privat: nur dieser Benutzer sieht das Modell
    private_owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True, default=None)

    files: Mapped[list["File"]] = relationship(
        back_populates="model", cascade="all, delete-orphan", order_by="File.filename"
    )
    tags: Mapped[list["Tag"]] = relationship(
        secondary=model_tags, back_populates="models", order_by="Tag.name"
    )

    @property
    def is_private(self) -> bool:
        return self.private_owner_id is not None

    @property
    def status_label(self) -> str:
        return STATUSES.get(self.status, self.status)

    @property
    def model_files(self) -> list["File"]:
        return [f for f in self.files if f.kind == "model"]

    @property
    def file_types(self) -> list[str]:
        """Dateitypen der 3D-Dateien, z. B. ["3MF", "STL"] (für die Kacheln)."""
        types = {f.filename.rsplit(".", 1)[-1].upper() for f in self.model_files if "." in f.filename}
        return sorted(types)


class File(Base):
    __tablename__ = "files"

    id: Mapped[int] = mapped_column(primary_key=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("models.id", ondelete="CASCADE"))
    filename: Mapped[str] = mapped_column(String(300))
    stored_path: Mapped[str] = mapped_column(String(500))  # relativ zu files_dir()
    size: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(20), default="other")  # model | image | other
    sha256: Mapped[str | None] = mapped_column(String(64), index=True, default=None)

    model: Mapped[Model] = relationship(back_populates="files")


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
    password_hash: Mapped[str] = mapped_column(String(300))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
