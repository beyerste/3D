"""Vorschaubild von Hand auswählen."""

import io
import sqlite3
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.thumbnails import PNG_SIGNATURE

PLATE1, PLATE2, VIEW = (PNG_SIGNATURE + x for x in (b"platte-1", b"platte-2", b"ansicht"))
PHOTO_A, PHOTO_B = b"\xff\xd8a", b"\xff\xd8b"


def make_3mf() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr("Metadata/plate_1.png", PLATE1)
        zf.writestr("Metadata/plate_2.png", PLATE2)
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.reset_engine()
    with TestClient(app) as c:
        yield c
    db.reset_engine()


def upload(client, *files):
    r = client.post("/models", files=[("files", (n, io.BytesIO(c))) for n, c in files], follow_redirects=False)
    return int(r.headers["location"].rsplit("/", 1)[1])


def choose(client, model_id, cover):
    return client.post(f"/api/models/{model_id}/cover", json={"cover": cover}).status_code


def preview(client, model_id):
    return client.get(f"/models/{model_id}/preview").content


def file_id(client, content):
    return next(i for i in range(1, 10) if client.get(f"/files/{i}/view").content == content)


def test_choose_photo_and_back_to_automatic(client):
    mid = upload(client, ("a.jpg", PHOTO_A), ("b.jpg", PHOTO_B), ("teil.stl", b"solid"))
    b = file_id(client, PHOTO_B)
    assert preview(client, mid) == PHOTO_A
    assert choose(client, mid, f"file:{b}") == 200
    assert preview(client, mid) == PHOTO_B
    # Neue Bildadresse, damit der Browser kein altes Bild zeigt
    assert f"/models/{mid}/preview?v=file%3A{b}" in client.get("/").text
    page = client.get(f"/models/{mid}").text
    assert page.count("✓ Vorschaubild") == 1 and 'data-cover=""' in page
    assert choose(client, mid, "") == 200
    assert preview(client, mid) == PHOTO_A


def test_choose_plate_from_3mf_over_photo(client):
    mid = upload(client, ("a.jpg", PHOTO_A), ("teil.3mf", make_3mf()))
    f = next(i for i in (1, 2) if client.get(f"/files/{i}/view").content != PHOTO_A)
    assert choose(client, mid, f"3mf:{f}:Metadata/plate_2.png") == 200
    r = client.get(f"/models/{mid}/preview")
    assert r.content == PLATE2 and r.headers["content-type"] == "image/png"


def test_3d_view_as_cover(client, tmp_path):
    mid = upload(client, ("teil.3mf", make_3mf()))
    url = f"/api/models/{mid}/cover/ansicht"
    assert client.post(url, content=b"kein png").status_code == 400
    assert client.post(url, content=VIEW).status_code == 200
    assert preview(client, mid) == VIEW
    # Automatik bringt das ursprüngliche 3MF-Bild zurück, die Ansicht wird aufgeräumt
    assert choose(client, mid, "") == 200
    assert preview(client, mid) == PLATE1
    assert not list(tmp_path.rglob("*-ansicht.png"))


def test_foreign_or_unknown_images_are_rejected(client):
    mid = upload(client, ("a.jpg", PHOTO_A), ("teil.3mf", make_3mf()), ("x.svg", b"<svg/>"))
    other = upload(client, ("b.jpg", PHOTO_B))
    foreign = file_id(client, PHOTO_B)
    svg = file_id(client, b"<svg/>")
    for cover in (f"file:{foreign}", f"file:{svg}", "3mf:2:3D/3dmodel.model", "ansicht:1", "quatsch"):
        assert choose(client, mid, cover) == 400, cover
    assert preview(client, mid) == PHOTO_A


def test_removing_chosen_file_falls_back(client):
    mid = upload(client, ("a.jpg", PHOTO_A), ("b.jpg", PHOTO_B))
    b = file_id(client, PHOTO_B)
    choose(client, mid, f"file:{b}")
    client.post(f"/models/{mid}/edit", data={"title": "T", "remove_files": [b]})
    assert preview(client, mid) == PHOTO_A
    assert 'data-cover=""' not in client.get(f"/models/{mid}").text


def test_merge_keeps_choice_of_target(client):
    target = upload(client, ("b.jpg", PHOTO_B), ("c.jpg", b"\xff\xd8c"))
    source = upload(client, ("a.jpg", PHOTO_A))
    choose(client, target, f"file:{file_id(client, PHOTO_B)}")
    r = client.post("/api/models/merge", json={"ids": [target, source], "target_id": target})
    assert r.status_code == 200
    assert preview(client, target) == PHOTO_B


def test_existing_database_gets_column(client, tmp_path):
    mid = upload(client, ("a.jpg", PHOTO_A))
    db.reset_engine()
    path = next(p for p in tmp_path.iterdir() if p.suffix in (".db", ".sqlite", ".sqlite3"))
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE models DROP COLUMN cover")
    assert preview(client, mid) == PHOTO_A
