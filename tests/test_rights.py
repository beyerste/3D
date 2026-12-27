"""Bearbeiten und Löschen nur für den Ersteller eines Modells und für Admins."""

import io
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app


@pytest.fixture()
def clients(tmp_path, monkeypatch):
    """Admin „admin“, Producer „anna“ und Benutzer „ben“, jeweils angemeldet."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    monkeypatch.delenv("APP_USER", raising=False)
    db.reset_engine()
    admin, anna, ben = TestClient(app), TestClient(app), TestClient(app)
    for c in (admin, anna, ben):
        c.__enter__()
    admin.post("/login", data={"username": "admin", "password": "geheim"})
    for name, role in (("anna", "producer"), ("ben", "benutzer")):
        admin.post("/benutzer", data={"username": name, "password": name + "-pw", "rolle": role})
    anna.post("/login", data={"username": "anna", "password": "anna-pw"})
    ben.post("/login", data={"username": "ben", "password": "ben-pw"})
    yield admin, anna, ben
    for c in (admin, anna, ben):
        c.__exit__(None, None, None)
    db.reset_engine()


def create(client, title, tags=""):
    r = client.post(
        "/models",
        data={"title": title, "tags": tags},
        files=[("files", ("teil.stl", io.BytesIO(title.encode() + b"\nsolid\nendsolid\n")))],
        follow_redirects=False,
    )
    return r.headers["location"].rsplit("/", 1)[1]


def test_only_creator_and_admin_may_edit(clients):
    admin, anna, ben = clients
    mid = create(anna, "Annas Halter", tags="Küche")

    # Ben sieht das Modell, aber keine Knöpfe zum Ändern
    page = ben.get(f"/models/{mid}").text
    assert "Annas Halter" in page and "von anna" in page
    assert f"/models/{mid}/edit" not in page and f"/models/{mid}/delete" not in page
    assert "tag-edit-btn" not in page
    # … und auch direkt geht nichts
    for url in (f"/models/{mid}/edit", f"/models/{mid}/delete"):
        assert ben.get(url).status_code == 403, url
    for url in (f"/models/{mid}/edit", f"/models/{mid}/delete", f"/models/{mid}/3mf-daten", f"/models/{mid}/thumbnail/reset"):
        assert ben.post(url, data={"title": "Bens"}).status_code == 403, url
    assert ben.post(f"/api/models/{mid}/tags", json={"tags": ["x"]}).status_code == 403
    assert ben.post(f"/api/models/{mid}/cover", json={"cover": ""}).status_code == 403
    assert ben.post(f"/api/models/{mid}/cover/ansicht", content=b"x").status_code == 403
    assert ben.post("/api/models/bulk", json={"ids": [mid], "status": "gedruckt"}).json() == {"updated": 0, "skipped": 1}
    assert ben.get(f"/models/{mid}").status_code == 200
    # Herunterladen dürfen alle
    assert "/download" in page

    # Ersteller und Admin dürfen
    for client in (anna, admin):
        page = client.get(f"/models/{mid}").text
        assert f"/models/{mid}/edit" in page and f"/models/{mid}/delete" in page
        assert client.post(f"/api/models/{mid}/tags", json={"tags": ["Küche", "Neu"]}).status_code == 200
    assert admin.post("/api/models/bulk", json={"ids": [mid], "status": "gedruckt"}).json() == {"updated": 1, "skipped": 0}
    r = anna.post(f"/models/{mid}/edit", data={"title": "Neu", "status": ""}, follow_redirects=False)
    assert r.status_code == 303
    assert admin.post(f"/models/{mid}/delete", follow_redirects=False).status_code == 303
    assert anna.get(f"/models/{mid}").status_code == 404


def test_overview_locks_foreign_models(clients):
    _, anna, ben = clients
    annas = create(anna, "Annas")
    create(ben, "Bens")
    html = ben.get("/?sort=az").text
    assert html.count('class="card locked"') == 1
    assert f'class="card locked" data-id="{annas}"' in html


def test_merge_needs_rights_on_all_models(clients):
    admin, anna, ben = clients
    a, b = create(anna, "A"), create(ben, "B")
    assert ben.post("/api/models/merge", json={"ids": [a, b], "target_id": b}).status_code == 403
    assert ben.post("/api/models/merge", json={"ids": [a, b], "target_id": a}).status_code == 403
    assert admin.post("/api/models/merge", json={"ids": [a, b], "target_id": a}).json() == {"id": a}


def test_tag_admin_only(clients):
    admin, anna, _ = clients
    create(anna, "A", tags="Deko")
    tag_id = admin.get("/api/tags").json()["tags"][0]["id"]
    page = anna.get("/tags").text
    assert "Deko" in page and "/rename" not in page
    assert anna.post(f"/tags/{tag_id}/rename", data={"name": "X"}).status_code == 403
    assert anna.post(f"/tags/{tag_id}/delete").status_code == 403
    assert "/rename" in admin.get("/tags").text
    admin.post(f"/tags/{tag_id}/rename", data={"name": "Dekoration"})
    assert admin.get("/api/tags").json()["tags"][0]["name"] == "Dekoration"


def test_deleted_users_models_go_to_admins(clients):
    admin, anna, ben = clients
    mid = create(ben, "Bens")
    ben_id = 3
    admin.post(f"/benutzer/{ben_id}/delete")
    assert f"/models/{mid}/edit" not in anna.get(f"/models/{mid}").text
    assert f"/models/{mid}/edit" in admin.get(f"/models/{mid}").text


def test_migration_sets_creator_for_private_models(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.reset_engine()
    # Datenbank im Stand vor dem Ersteller-Feld
    con = sqlite3.connect(tmp_path / "db.sqlite3")
    con.execute(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(100), key VARCHAR(100) UNIQUE,"
        " password_hash VARCHAR(300), is_admin BOOLEAN, created_at DATETIME)"
    )
    con.execute(
        "CREATE TABLE models (id INTEGER PRIMARY KEY, title VARCHAR(300), description TEXT, status VARCHAR(30),"
        " source_path VARCHAR(1000), created_at DATETIME, private_owner_id INTEGER REFERENCES users(id),"
        " filaments VARCHAR(200) NOT NULL DEFAULT '')"
    )
    con.execute("INSERT INTO users VALUES (5, 'u', 'u', 'x', 0, '2026-01-01')")
    con.execute("INSERT INTO models (id, title, description, status, created_at) VALUES (1, 'Alt', '', '', '2026-01-01')")
    con.execute(
        "INSERT INTO models (id, title, description, status, created_at, private_owner_id)"
        " VALUES (2, 'Privat', '', '', '2026-01-01', 5)"
    )
    con.commit()
    con.close()

    db.get_engine()
    with db.open_session() as session:
        from app.models import Model, User

        assert session.get(User, 5).name == "u"  # noch ohne Anzeigenamen
        assert session.get(Model, 1).created_by_id is None
        assert session.get(Model, 2).created_by_id == 5
    db.reset_engine()
