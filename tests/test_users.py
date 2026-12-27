import pytest
from fastapi.testclient import TestClient

from app import db
from app.auth import hash_password, verify_password
from app.main import app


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
    assert "Abmelden" in page and 'href="/benutzer"' in page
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
    assert '>Anna Muster</a>' in anna.get("/").text
    anna.post("/models", data={"title": "Vase"}, files={"files": ("vase.stl", b"solid x", "model/stl")})
    page = admin.get("/models/1").text
    assert "von Anna Muster" in page and ">Anna Muster</option>" in page

    # Selbst ändern, leeren stellt den Anmeldenamen wieder her
    assert "als „Anni“ angezeigt" in anna.post("/konto/anzeigename", data={"display_name": "Anni"}).text
    assert "von Anni" in admin.get("/models/1").text
    anna.post("/konto/anzeigename", data={"display_name": " "})
    assert "von anna" in admin.get("/models/1").text

    # Der Admin darf ihn für andere setzen, andere nicht
    assert anna.post("/benutzer/1/anzeigename", data={"display_name": "x"}).status_code == 403
    assert "als „Anna M.“ angezeigt" in admin.post("/benutzer/2/anzeigename", data={"display_name": "Anna M."}).text


def test_display_name_is_unique(make_client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    admin = make_client()
    login(admin, "admin", "geheim")
    admin.post("/benutzer", data={"username": "anna", "display_name": "Anna M.", "password": "annas-pw"})
    for taken in ("ANNA", "anna m."):
        r = admin.post("/konto/anzeigename", data={"display_name": taken})
        assert r.status_code == 400 and "verwendet schon ein anderer" in r.text
        r = admin.post("/benutzer", data={"username": "neu", "display_name": taken, "password": "123456"})
        assert r.status_code == 400
    r = admin.post("/benutzer", data={"username": "Anna M.", "password": "123456"})
    assert r.status_code == 400 and "Anzeigename eines anderen" in r.text
    assert admin.post("/konto/anzeigename", data={"display_name": "x" * 101}).status_code == 400
    # Der eigene Name ist nicht vergeben
    assert admin.post("/konto/anzeigename", data={"display_name": "Admin"}).status_code == 200
