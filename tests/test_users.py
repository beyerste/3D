import re

import pytest
from fastapi.testclient import TestClient

from app import db
from app.auth import hash_password, verify_password
from app.main import app
from tests.helpers import uuid_of


@pytest.fixture()
def make_client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("APP_USER", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    db.reset_engine()
    clients = []

    def make():
        c = TestClient(app)
        c.__enter__()
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.__exit__(None, None, None)
    db.reset_engine()


def login(client, username, password, next="/"):
    return client.post(
        "/login", data={"username": username, "password": password, "next": next}, follow_redirects=False
    )


def test_hashing():
    h = hash_password("geheim")
    assert verify_password("geheim", h)
    assert not verify_password("falsch", h)
    assert not verify_password("geheim", "kaputt")


def test_open_without_users(make_client):
    c = make_client()
    assert c.get("/").status_code == 200
    assert "Ersten Benutzer" in c.get("/benutzer").text


def test_existing_password_becomes_admin(make_client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    c = make_client()
    r = c.get("/models/new", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=%2Fmodels%2Fnew"
    assert c.get("/api/tags").status_code == 401
    assert c.post("/models/1/delete").status_code == 401
    assert c.get("/static/style.css").status_code == 200  # für die Anmeldeseite
    assert login(c, "admin", "falsch").status_code == 401
    r = login(c, "Admin", "geheim", next="/models/new")
    assert r.status_code == 303 and r.headers["location"] == "/models/new"
    page = c.get("/").text
    assert 'href="/konto"' in page and 'href="/benutzer"' in page
    assert "Abmelden" not in page and 'action="/logout"' in c.get("/konto").text
    assert "Admin" in c.get("/benutzer").text
    # Später geändertes APP_PASSWORD legt keinen weiteren Admin an
    monkeypatch.setenv("APP_PASSWORD", "anders")
    assert c.get("/benutzer").text.count("<tr>") == 2  # Kopfzeile + admin


def test_admin_adds_user(make_client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    admin = make_client()
    login(admin, "admin", "geheim")
    r = admin.post("/benutzer", data={"username": "Anna", "password": "kurz"})
    assert r.status_code == 400 and "mindestens 6" in r.text
    r = admin.post("/benutzer", data={"username": "Anna", "password": "annas-pw"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Anna" in admin.get("/benutzer").text
    assert "gibt es schon" in admin.post("/benutzer", data={"username": "anna", "password": "annas-pw"}).text

    anna = make_client()
    assert login(anna, "anna", "annas-pw").status_code == 303
    page = anna.get("/").text
    assert "Anna" in page and 'href="/benutzer"' not in page
    assert anna.get("/benutzer").status_code == 403
    assert anna.post("/benutzer", data={"username": "x", "password": "123456"}).status_code == 403

    # Admin setzt neues Passwort: alte Sitzung von Anna wird ungültig
    anna_id = 2
    admin.post(f"/benutzer/{anna_id}/passwort", data={"password": "neues-pw"})
    assert anna.get("/", follow_redirects=False).status_code == 303
    assert login(anna, "anna", "neues-pw").status_code == 303

    # Producer verwaltet Drucker und Filament, aber keine Benutzer
    assert anna.post("/drucker", data={"name": "P1S"}).status_code == 403
    r = admin.post(f"/benutzer/{anna_id}/rolle", data={"rolle": "producer"})
    assert "„Anna“ ist jetzt Producer" in r.text
    assert anna.post("/drucker", data={"name": "P1S"}).status_code == 200
    assert anna.post("/filament", data={"material": "PLA"}).status_code == 200
    assert anna.get("/benutzer").status_code == 403 and "Producer" in anna.get("/konto").text
    assert admin.post(f"/benutzer/{anna_id}/rolle", data={"rolle": "chef"}).status_code == 400

    # Zum Admin machen und wieder löschen
    admin.post(f"/benutzer/{anna_id}/rolle", data={"rolle": "admin"})
    assert anna.get("/benutzer").status_code == 200
    admin.post(f"/benutzer/{anna_id}/delete")
    assert "Anna" not in admin.get("/benutzer").text
    assert anna.get("/", follow_redirects=False).status_code == 303


def test_admin_cannot_remove_self(make_client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    c = make_client()
    login(c, "admin", "geheim")
    assert "nicht selbst löschen" in c.post("/benutzer/1/delete").text
    assert "eigene Rolle nicht" in c.post("/benutzer/1/rolle", data={"rolle": "benutzer"}).text


def test_change_own_password_and_logout(make_client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    c = make_client()
    login(c, "admin", "geheim")
    assert "stimmt nicht" in c.post("/konto/passwort", data={"current": "x", "new": "neu123", "repeat": "neu123"}).text
    assert "überein" in c.post("/konto/passwort", data={"current": "geheim", "new": "neu123", "repeat": "neu124"}).text
    r = c.post("/konto/passwort", data={"current": "geheim", "new": "neu123", "repeat": "neu123"})
    assert "Passwort geändert" in r.text  # bleibt angemeldet
    c.post("/logout")
    assert c.get("/", follow_redirects=False).status_code == 303
    assert login(c, "admin", "geheim").status_code == 401
    assert login(c, "admin", "neu123").status_code == 303


def test_first_user_without_password(make_client):
    c = make_client()
    r = c.post("/benutzer", data={"username": "stefan", "password": "123456"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Admin" in c.get("/benutzer").text  # gleich angemeldet und Admin
    other = make_client()
    assert other.get("/", follow_redirects=False).status_code == 303


def test_login_next_only_local(make_client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    c = make_client()
    assert login(c, "admin", "geheim", next="//evil.example").headers["location"] == "/"


def test_import_only_for_admins(make_client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    admin = make_client()
    login(admin, "admin", "geheim")
    assert 'href="/import"' in admin.get("/").text
    assert admin.get("/import").status_code == 200
    assert admin.post("/api/import/plan", json={"paths": ["a/b.stl"]}).status_code == 200
    admin.post("/benutzer", data={"username": "Anna", "password": "annas-pw"})

    anna = make_client()
    login(anna, "Anna", "annas-pw")
    assert 'href="/import"' not in anna.get("/").text
    assert anna.get("/import").status_code == 403
    assert anna.post("/api/import/plan", json={"paths": ["a/b.stl"]}).status_code == 403
    r = anna.post(
        "/api/import/model",
        data={"source_path": "a/b.stl", "title": "B"},
        files=[("files", ("b.stl", b"solid x", "application/octet-stream"))],
    )
    assert r.status_code == 403
    assert "/models/new" in anna.get("/").text  # Hochladen bleibt erlaubt


def test_display_name(make_client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    admin = make_client()
    login(admin, "admin", "geheim")
    new = {"username": "anna", "display_name": "  Anna   Muster ", "password": "annas-pw", "rolle": "producer"}
    admin.post("/benutzer", data=new)

    anna = make_client()
    assert login(anna, "Anna Muster", "annas-pw").status_code == 401  # angemeldet wird mit dem Anmeldenamen
    assert login(anna, "anna", "annas-pw").status_code == 303
    assert 'aria-label="Mein Konto (Anna Muster)"' in anna.get("/").text
    anna.post("/models", data={"title": "Vase"}, files={"files": ("vase.stl", b"solid x", "model/stl")})
    page = admin.get(f"/models/{uuid_of(1)}").text
    assert "von Anna Muster" in page and ">Anna Muster</option>" in page

    # Selbst ändern, leeren stellt den Anmeldenamen wieder her
    anna.post("/konto/namen", data={"display_name": "Anni"})
    assert "von Anni" in admin.get(f"/models/{uuid_of(1)}").text
    anna.post("/konto/namen", data={"display_name": " "})
    assert "von anna" in admin.get(f"/models/{uuid_of(1)}").text

    # Der Admin darf ihn für andere setzen, andere nicht
    assert anna.post("/benutzer/1/namen", data={"display_name": "x"}).status_code == 403
    admin.post("/benutzer/2/namen", data={"display_name": "Anna M."})
    assert "von Anna M." in admin.get(f"/models/{uuid_of(1)}").text
    assert admin.post("/konto/namen", data={"display_name": "x" * 101}).status_code == 400


def test_producer_name(make_client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    admin = make_client()
    login(admin, "admin", "geheim")
    for name, rolle in (("anna", "producer"), ("ben", "producer"), ("tom", "benutzer")):
        admin.post("/benutzer", data={"username": name, "display_name": "Alex", "password": "123456", "rolle": rolle})
    anna, tom = make_client(), make_client()
    login(anna, "anna", "123456")
    login(tom, "tom", "123456")
    tom.post("/models", data={"title": "Vase"}, files={"files": ("vase.stl", b"solid x", "model/stl")})

    # Gleiche Namen sind in der Auswahl am Anmeldenamen zu unterscheiden
    page = tom.get(f"/models/{uuid_of(1)}").text
    assert ">Alex (anna)</option>" in page and ">Alex (ben)</option>" in page

    r = anna.post("/konto/namen", data={"display_name": "Alex", "producer_name": "Werkstatt"})
    assert "Gespeichert" in r.text and "wird auch von" not in r.text
    page = tom.get(f"/models/{uuid_of(1)}").text
    assert ">Werkstatt</option>" in page and ">Alex</option>" in page
    tom.post(f"/models/{uuid_of(1)}/auftraege", data={"producer_id": "2"})
    assert "Producer: Werkstatt" in tom.get("/drucker").text
    assert "bei Werkstatt" in tom.get(f"/models/{uuid_of(1)}").text

    # Doppelt wird gespeichert, mit Hinweis
    r = admin.post("/benutzer/3/namen", data={"display_name": "Ben", "producer_name": "werkstatt"})
    assert "Der Producername „werkstatt“ wird auch von Alex verwendet." in r.text
    assert ">werkstatt (ben)</option>" in tom.get(f"/models/{uuid_of(1)}").text

    # Benutzer haben keinen Producernamen
    assert "Producername" not in tom.get("/konto").text
    tom.post("/konto/namen", data={"display_name": "Tom", "producer_name": "Werkstatt"})
    assert "wird auch von Alex verwendet" in admin.post(
        "/benutzer/3/namen", data={"display_name": "Ben", "producer_name": "Werkstatt"}
    ).text


def test_avatar(make_client, monkeypatch, tmp_path):
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    admin = make_client()
    login(admin, "admin", "geheim")
    for name in ("anna", "ben"):
        admin.post("/benutzer", data={"username": name, "password": f"{name}s-pw", "rolle": "benutzer"})
    anna, ben = make_client(), make_client()
    login(anna, "anna", "annas-pw")
    login(ben, "ben", "bens-pw")
    anna.post("/models", data={"title": "Vase"}, files={"files": ("vase.stl", b"solid x", "model/stl")})
    stored = lambda: [p.read_bytes() for p in (tmp_path / "files" / "avatars").glob("*")]  # noqa: E731

    assert ">A</span>" in anna.get("/konto").text  # ohne Bild: Anfangsbuchstabe
    assert ben.get("/benutzer/2/bild").status_code == 404

    jpeg = b"\xff\xd8\xff\xe0eins"
    assert "Profilbild gespeichert" in anna.post("/konto/bild", files={"bild": ("a.jpg", jpeg, "image/jpeg")}).text
    r = ben.get("/benutzer/2/bild")
    assert r.content == jpeg and r.headers["content-type"] == "image/jpeg"
    assert 'src="/benutzer/2/bild?v=' in ben.get(f"/models/{uuid_of(1)}").text
    assert make_client().get("/benutzer/2/bild", follow_redirects=False).status_code == 303  # nur angemeldet

    # Unbrauchbares lässt das bisherige Bild stehen, ein neues ersetzt es
    for bad in (b"<svg/>", jpeg + b"x" * 2 * 1024 * 1024):
        assert anna.post("/konto/bild", files={"bild": ("a.jpg", bad, "image/jpeg")}).status_code == 400
    assert stored() == [jpeg]
    anna.post("/konto/bild", files={"bild": ("a.jpg", jpeg + b"2", "image/jpeg")})
    assert stored() == [jpeg + b"2"]

    # Entfernen: selbst oder durch Admins
    assert ben.post("/benutzer/2/bild/entfernen").status_code == 403
    admin.post("/benutzer/2/bild/entfernen")
    assert stored() == [] and "/benutzer/2/bild" not in ben.get(f"/models/{uuid_of(1)}").text
    anna.post("/konto/bild", files={"bild": ("a.jpg", jpeg, "image/jpeg")})
    anna.post("/konto/bild/entfernen")
    assert stored() == []

    # Mit dem Benutzer verschwindet auch sein Bild
    anna.post("/konto/bild", files={"bild": ("a.jpg", jpeg, "image/jpeg")})
    admin.post("/benutzer/2/delete")
    assert stored() == []


def menu_links(client):
    menu = re.search(r'<details class="menu".*?</details>', client.get("/").text, re.S).group(0)
    return re.findall(r'<a href="([^"]+)"', menu)


def test_burger_menu_entries(make_client, monkeypatch):
    everyone = ["/tags", "/filament", "/drucker", "/papierkorb"]
    admins = everyone + ["/benutzer", "/slicen", "/import"]
    assert menu_links(make_client()) == admins  # ohne Benutzer ist die Seite offen
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    db.reset_engine()
    admin, anna = make_client(), make_client()
    login(admin, "admin", "geheim")
    admin.post("/benutzer", data={"username": "anna", "password": "annas-pw"})
    login(anna, "anna", "annas-pw")
    assert menu_links(admin) == admins
    assert menu_links(anna) == everyone
    page = anna.get("/").text
    assert 'aria-label="Menü"' in page and 'aria-label="Hochladen"' in page and 'aria-label="Mein Konto (anna)"' in page
    assert 'id="main-menu"' not in make_client().get("/login").text
