"""Benutzer und Anmeldung: Passwort-Hashes, Sitzungs-Cookie, erster Admin."""

import hashlib
import hmac
import os
import secrets
import time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import data_dir
from .models import User

COOKIE_NAME = "sitzung"
SESSION_SECONDS = 30 * 24 * 3600  # 30 Tage angemeldet bleiben
MIN_PASSWORD_LENGTH = 6

_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


def user_key(username: str) -> str:
    return username.strip().casefold()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        given = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(digest) // 2
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(given.hex(), digest)


def _secret() -> bytes:
    """Zufälliger Schlüssel zum Signieren der Cookies, liegt im Datenverzeichnis."""
    path = data_dir() / "secret_key"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(secrets.token_hex(32))
    return path.read_text().strip().encode()


def _signature(user: User, expires: int) -> str:
    # Der Passwort-Hash fließt mit ein: nach einer Passwortänderung sind alte Sitzungen ungültig.
    msg = f"{user.id}.{expires}.{user.password_hash}".encode()
    return hmac.new(_secret(), msg, hashlib.sha256).hexdigest()


def make_session_cookie(user: User) -> str:
    expires = int(time.time()) + SESSION_SECONDS
    return f"{user.id}.{expires}.{_signature(user, expires)}"


def user_from_cookie(session: Session, value: str | None) -> User | None:
    if not value:
        return None
    try:
        user_id, expires, sig = value.split(".")
        user_id, expires = int(user_id), int(expires)
    except ValueError:
        return None
    if expires < time.time():
        return None
    user = session.get(User, user_id)
    if user is None or not hmac.compare_digest(_signature(user, expires), sig):
        return None
    return user


def user_count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(User)) or 0


def admin_count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(User).where(User.is_admin.is_(True))) or 0


def find_user(session: Session, username: str) -> User | None:
    return session.scalar(select(User).where(User.key == user_key(username)))


def ensure_initial_admin(session: Session) -> None:
    """Bisherigen Zugang (APP_USER/APP_PASSWORD) als ersten Admin übernehmen, solange es keine Benutzer gibt."""
    password = os.environ.get("APP_PASSWORD", "")
    if not password or user_count(session):
        return
    username = os.environ.get("APP_USER", "admin").strip() or "admin"
    session.add(User(username=username, key=user_key(username), password_hash=hash_password(password), is_admin=True))
    session.commit()


def validate_new_user(session: Session, username: str, password: str) -> str | None:
    """Fehlermeldung für ungültige Eingaben, sonst None."""
    username = username.strip()
    if not username:
        return "Bitte einen Anmeldenamen angeben."
    if len(username) > 100 or ":" in username:
        return "Der Anmeldename darf höchstens 100 Zeichen lang sein und keinen Doppelpunkt enthalten."
    if find_user(session, username):
        return f"Den Benutzer „{username}“ gibt es schon."
    if _name_taken(session, username):
        return f"„{username}“ ist schon der Anzeigename eines anderen Benutzers."
    return validate_password(password)


def users_by_name(session: Session, *where) -> list[User]:
    """Benutzer, sortiert nach dem Namen, der auf den Seiten steht."""
    return sorted(session.scalars(select(User).where(*where)), key=lambda u: (user_key(u.name), u.id))


def _name_taken(session: Session, name: str, user: User | None = None) -> bool:
    """Trägt ein anderer Benutzer den Namen schon, als Anmelde- oder Anzeigenamen?"""
    key = user_key(name)
    return any(key in (u.key, user_key(u.display_name)) for u in session.scalars(select(User)) if u is not user)


def clean_display_name(name: str) -> str:
    return " ".join(name.split())


def validate_display_name(session: Session, name: str, user: User | None = None) -> str | None:
    """Fehlermeldung für ungültige Eingaben, sonst None. Leer ist erlaubt, dann gilt der Anmeldename."""
    name = clean_display_name(name)
    if len(name) > 100:
        return "Der Anzeigename darf höchstens 100 Zeichen lang sein."
    if name and _name_taken(session, name, user):
        return f"Den Namen „{name}“ verwendet schon ein anderer Benutzer."
    return None


def validate_password(password: str) -> str | None:
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Das Passwort muss mindestens {MIN_PASSWORD_LENGTH} Zeichen lang sein."
    return None


def set_role(user: User, role: str) -> None:
    user.is_admin = role == "admin"
    user.is_producer = role == "producer"


def create_user(session: Session, username: str, password: str, role: str, display_name: str = "") -> User:
    username = username.strip()
    user = User(
        username=username,
        key=user_key(username),
        display_name=clean_display_name(display_name),
        password_hash=hash_password(password),
    )
    set_role(user, role)
    session.add(user)
    session.commit()
    return user


# --- Kurzlebige Download-Links (z. B. für Bambu Studio, das keine Anmeldung kennt) ---

FILE_LINK_SECONDS = 10 * 60


def _file_link_signature(file_id: int, expires: int) -> str:
    msg = f"datei.{file_id}.{expires}".encode()
    return hmac.new(_secret(), msg, hashlib.sha256).hexdigest()


def make_file_link_token(file_id: int, now: float | None = None) -> tuple[int, str]:
    """Ablaufzeit und Signatur für einen Download-Link ohne Anmeldung."""
    expires = int(now if now is not None else time.time()) + FILE_LINK_SECONDS
    return expires, _file_link_signature(file_id, expires)


def check_file_link_token(file_id: int, expires: int, signature: str) -> bool:
    if expires < time.time():
        return False
    return hmac.compare_digest(_file_link_signature(file_id, expires), signature)
