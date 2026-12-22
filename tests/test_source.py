"""Quelle (Link) und Lizenz eines Modells."""

import io
import sqlite3
import zipfile

import pytest

from app import db
from app.importer import thingiverse_url
from app.main import _clean_url
from app.models import Model
from tests.test_rights import clients, create  # noqa: F401


@pytest.mark.parametrize("raw, expected", [
    ("", ""),
    (" https://www.printables.com/model/1-x ", "https://www.printables.com/model/1-x"),
    ("makerworld.com/de/models/5", "https://makerworld.com/de/models/5"),
    ("javascript:alert(1)", None),
    ("javascript://x.de/%0aalert(1)", None),
    ("https://a b.de", None),
    ("https://[", None),
    ("nur Text", None),
])
def test_clean_url(raw, expected):
    assert _clean_url(raw) == expected


def test_thingiverse_url():
    assert thingiverse_url("Deko/Vase - 1234567") == "https://www.thingiverse.com/thing:1234567"
    assert thingiverse_url("Deko/Teil - 2") == ""
    assert thingiverse_url("Deko/Vase - 1234567.stl") == ""


def test_edit_and_show(clients):
    _, anna, _ = clients
    mid = create(anna, "Halter")
    anna.post(f"/models/{mid}/edit", data={"title": "Halter", "source_url": "www.printables.com/model/1", "license": "CC0"})
    page = anna.get(f"/models/{mid}").text
    assert 'href="https://www.printables.com/model/1"' in page and ">Printables</a>" in page and "Lizenz: CC0" in page
    r = anna.post(f"/models/{mid}/edit", data={"title": "Halter", "source_url": "javascript:alert(1)"})
    assert r.status_code == 400 and "muss ein Link sein" in r.text
    # Formulare ohne diese Felder lassen sie unverändert
    anna.post(f"/models/{mid}/edit", data={"title": "Halter"})
    assert "Lizenz: CC0" in anna.get(f"/models/{mid}").text


def test_upload_takes_license_from_3mf(clients):
    _, anna, _ = clients
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", '<model><metadata name="License">BY-NC-SA</metadata><resources/></model>')

    def upload(**data):
        return anna.post("/models", data=data, files=[("files", ("a.3mf", io.BytesIO(buf.getvalue())))]).text

    assert "Lizenz: BY-NC-SA" in upload(title="A", source_url="https://example.org/x")
    assert "Lizenz: CC0" in upload(title="B", license="CC0")  # von Hand geht vor
    r = anna.post("/models", data={"title": "C", "source_url": "quatsch"}, files=[("files", ("a.stl", io.BytesIO(b"x")))])
    assert r.status_code == 400 and 'value="quatsch"' in r.text


def test_import_links_thingiverse(clients):
    admin, _, _ = clients
    r = admin.post(
        "/api/import/model",
        data={"source_path": "Deko/Vase - 1234567", "title": "Vase"},
        files=[("files", ("vase.stl", io.BytesIO(b"solid vase\nendsolid\n")))],
    )
    assert "https://www.thingiverse.com/thing:1234567" in admin.get(f"/models/{r.json()['id']}").text


def test_migration_links_existing_thingiverse_models(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.reset_engine()
    con = sqlite3.connect(tmp_path / "db.sqlite3")
    con.execute(
        "CREATE TABLE models (id INTEGER PRIMARY KEY, title VARCHAR(300), description TEXT, status VARCHAR(30),"
        " source_path VARCHAR(1000), created_at DATETIME)"
    )
    con.execute("INSERT INTO models VALUES (1, 'Vase', '', '', 'Deko/Vase - 1234567', '2026-01-01')")
    con.execute("INSERT INTO models VALUES (2, 'Halter', '', '', 'Deko/Halter.stl', '2026-01-01')")
    con.commit()
    con.close()
    with db.open_session() as session:
        assert session.get(Model, 1).source_url == "https://www.thingiverse.com/thing:1234567"
        assert session.get(Model, 2).source_url == "" and session.get(Model, 2).deleted_at is None
    db.reset_engine()
