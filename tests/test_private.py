import io
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.main import app


@pytest.fixture()
def clients(tmp_path, monkeypatch):
    """Admin „admin“ und Benutzerin „anna“, jeweils angemeldet."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    monkeypatch.delenv("APP_USER", raising=False)
    db.reset_engine()
    admin, anna = TestClient(app), TestClient(app)
    admin.__enter__(), anna.__enter__()
    admin.post("/login", data={"username": "admin", "password": "geheim"})
    admin.post("/benutzer", data={"username": "anna", "password": "annas-pw"})
    anna.post("/login", data={"username": "anna", "password": "annas-pw"})
    yield admin, anna
    admin.__exit__(None, None, None), anna.__exit__(None, None, None)
    db.reset_engine()


def create(client, title, private=False, tags="", content=b"solid\nendsolid\n"):
    data = {"title": title, "tags": tags}
    if private:
        data["private"] = "1"
    r = client.post("/models", data=data, files=[("files", ("teil.stl", io.BytesIO(content)))], follow_redirects=False)
    return r.headers["location"].rsplit("/", 1)[1]


def titles(client, query="sort=az"):
    return re.findall(r'class="card-title">([^<]+)<', client.get("/?" + query).text)


def test_private_only_visible_to_owner(clients):
    admin, anna = clients
    create(admin, "Öffentlich")
    secret = create(anna, "Geheim", private=True, tags="Nur Anna")
    assert titles(anna) == ["Geheim", "Öffentlich"]
    assert titles(admin) == ["Öffentlich"]
    assert "🔒 privat" in anna.get(f"/models/{secret}").text
    file_id = int(re.search(r"/files/(\d+)/download", anna.get(f"/models/{secret}").text).group(1))
    # Für andere (auch Admins) gibt es das Modell nicht
    for url in (f"/models/{secret}", f"/models/{secret}/edit", f"/models/{secret}/delete", f"/models/{secret}/preview",
                f"/files/{file_id}/view", f"/files/{file_id}/download"):
        assert admin.get(url).status_code == 404, url
    assert admin.post(f"/models/{secret}/delete").status_code == 404
    assert admin.post(f"/api/models/{secret}/tags", json={"tags": ["x"]}).status_code == 404
    assert admin.post("/api/models/bulk", json={"ids": [secret], "status": "gedruckt"}).json() == {"updated": 0, "skipped": 0}
    # Tags fremder privater Modelle tauchen nirgends auf
    assert "Nur Anna" not in admin.get("/tags").text
    assert "Nur Anna" not in str(admin.get("/api/tags").json())
    assert "Nur Anna" in str(anna.get("/api/tags").json())
    assert "Nur Anna" not in admin.get("/models/new").text


def test_toggle_private_and_filter(clients):
    admin, anna = clients
    mid = create(anna, "Halter")
    create(anna, "Anderes")
    page = anna.get(f"/models/{mid}/edit").text
    assert 'name="private"' in page and "checked" not in page.split('name="private"')[1].split(">")[0]
    anna.post(f"/models/{mid}/edit", data={"title": "Halter", "private": "1"})
    assert titles(admin) == ["Anderes"]
    assert "🔒 Privat</span><span class=\"count\">1</span>" in anna.get("/?sort=az").text
    assert titles(anna, "sort=az&privat=1") == ["Halter"]
    # Wieder öffentlich (Checkbox nicht gesetzt)
    anna.post(f"/models/{mid}/edit", data={"title": "Halter"})
    assert titles(admin) == ["Anderes", "Halter"]
    # Mehrfachauswahl
    anna.post("/api/models/bulk", json={"ids": [mid], "private": True})
    assert titles(admin) == ["Anderes"]
    anna.post("/api/models/bulk", json={"ids": [mid], "private": False})
    assert titles(admin) == ["Anderes", "Halter"]


def test_duplicates_and_merge_respect_privacy(clients):
    admin, anna = clients
    secret = create(anna, "Geheim", private=True)
    public = create(admin, "Gleicher Inhalt")
    assert "Geheim" not in admin.get(f"/models/{public}").text
    r = admin.post("/api/models/merge", json={"ids": [public, secret], "target_id": public})
    assert r.status_code == 200
    assert titles(anna) == ["Geheim", "Gleicher Inhalt"]  # Annas Modell blieb unberührt


def test_deleted_users_private_models_go_to_admin(clients):
    admin, anna = clients
    create(anna, "Geheim", private=True)
    r = admin.post("/benutzer/2/delete")  # 1 = admin, 2 = anna
    assert "1 privates Modell gehört jetzt dir" in r.text
    assert titles(admin) == ["Geheim"]


def test_import_private(clients):
    admin, anna = clients
    r = admin.post(
        "/api/import/model",
        data={"source_path": "Deko/vase.stl", "title": "Vase", "private": "1"},
        files=[("files", ("vase.stl", io.BytesIO(b"solid vase\nendsolid\n")))],
    )
    assert r.json()["skipped"] is False
    assert titles(admin) == ["Vase"] and titles(anna) == []


def test_hide_private_models_per_user(clients):
    admin, anna = clients
    create(admin, "Chefsache", private=True)
    secret = create(anna, "Geheim", private=True, tags="Nur Anna")
    assert "checked" in anna.get("/konto").text.split('name="show_private"')[1].split(">")[0]  # Standard: anzeigen
    assert titles(anna, "sort=az&privat=1") == ["Geheim"]  # Filter wird als Cookie gemerkt

    assert "Übersicht ausgeblendet" in anna.post("/konto/anzeige").text
    assert "checked" not in anna.get("/konto").text.split('name="show_private"')[1].split(">")[0]
    page = anna.get("/").text  # stellt den gemerkten Filter „Privat“ wieder her
    assert "Geheim" not in page and "Nur Anna" not in page and "🔒 1 private ausgeblendet" in page
    assert "Alle Vorlagen hier sind privat und ausgeblendet" in page
    create(admin, "Öffentlich")
    assert titles(anna) == titles(anna, "sort=az&privat=1") == ["Öffentlich"]
    assert anna.get(f"/models/{secret}").status_code == 200
    # Gilt nur für Anna
    assert titles(admin) == ["Chefsache", "Öffentlich"]

    anna.post("/konto/anzeige", data={"show_private": "1"})
    assert titles(anna) == ["Geheim", "Öffentlich"]
    assert "ausgeblendet" not in anna.get("/?sort=az").text


def test_migration_shows_private_models(clients):
    _, anna = clients
    create(anna, "Geheim", private=True)
    with db.get_engine().begin() as conn:
        conn.execute(text("ALTER TABLE users DROP COLUMN show_private"))
    db.reset_engine()
    assert titles(anna) == ["Geheim"]


def test_no_private_option_without_login(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    db.reset_engine()
    with TestClient(app) as c:
        assert 'name="private"' not in c.get("/models/new").text
        create(c, "Ohne Anmeldung", private=True)
        assert titles(c) == ["Ohne Anmeldung"]
    db.reset_engine()
