"""Gemeinsame Helfer: Übersetzung zwischen der UUID (nach außen) und der internen Nummer eines Modells."""

from sqlalchemy import select

from app import db
from app.models import Model


def internal_id(model_uuid: str) -> int:
    """Interne Nummer, nach der Ablageordner und Vorschaubilder benannt sind."""
    with db.open_session() as session:
        return session.scalars(select(Model.id).where(Model.uuid == model_uuid)).one()


def uuid_of(model_id: int) -> str:
    with db.open_session() as session:
        return session.get(Model, model_id).uuid
