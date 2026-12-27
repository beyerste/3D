"""Druckvorlagen werden nach außen über ihre UUID angesprochen, nicht über eine fortlaufende Nummer."""

import re
import sqlite3
import uuid

from app import db
from tests.helpers import internal_id, uuid_of
from tests.test_printers import add_job, add_printer
from tests.test_rights import clients, create  # noqa: F401


def test_address_is_random_uuid(clients):
    _, anna, _ = clients
    a, b = create(anna, "A"), create(anna, "B")
    assert a != b and all(uuid.UUID(mid).version == 4 for mid in (a, b))
    assert "<h1>A</h1>" in anna.get(f"/models/{a}").text


def test_numbers_no_longer_work(clients):
    admin, anna, _ = clients
    mid = create(anna, "Halter")
    number = internal_id(mid)
    for client in (admin, anna):
        for url in (f"/models/{number}", f"/models/{number}/preview", f"/models/{number}/zip"):
            assert client.get(url).status_code == 404, url
    assert anna.post(f"/models/{number}/delete").status_code == 404
    assert anna.post("/api/models/bulk", json={"ids": [str(number)], "status": "gedruckt"}).json() == {"updated": 0, "skipped": 0}
    anna.post(f"/models/{mid}/delete")
    assert anna.post(f"/papierkorb/{number}/wiederherstellen").status_code == 404
    assert anna.post(f"/papierkorb/{mid}/wiederherstellen").url.path == f"/models/{mid}"


def test_pages_never_show_the_number(clients):
    _, anna, _ = clients
    mid, twin, gone = create(anna, "Halter"), create(anna, "Zwilling"), create(anna, "Weg")
    add_job(anna, mid, add_printer(anna))
    anna.post(f"/models/{mid}/drucke", files={"photo": ("foto.png", b"x")})
    anna.post(f"/models/{gone}/delete")
    seen = ""
    for url in ("/", f"/models/{mid}", f"/models/{mid}/edit", f"/models/{mid}/delete", f"/models/{mid}/gedruckt",
                "/drucke/1/bearbeiten", "/drucker", "/papierkorb", "/thumbnails/rest"):
        r = anna.get(url)
        assert r.status_code == 200, url
        assert not re.search(r"""/(models|papierkorb)/\d+["/?#]|data-(id|model-id|favorite)="\d+"|\?v=\d+/""", r.text), url
        seen += r.text
    assert all(f"/{i}" in seen for i in (mid, twin, gone))


def test_existing_models_get_a_lasting_uuid(clients, tmp_path):
    _, anna, _ = clients
    create(anna, "Alt 1"), create(anna, "Alt 2")
    db.reset_engine()
    with sqlite3.connect(tmp_path / "db.sqlite3") as conn:
        conn.execute("DROP INDEX ix_models_uuid")
        conn.execute("ALTER TABLE models DROP COLUMN uuid")
    first, second = uuid_of(1), uuid_of(2)
    assert first != second and uuid.UUID(first) and uuid.UUID(second)
    assert "<h1>Alt 1</h1>" in anna.get(f"/models/{first}").text
    db.reset_engine()  # Neustart: die Adressen bleiben
    assert (uuid_of(1), uuid_of(2)) == (first, second)
    with sqlite3.connect(tmp_path / "db.sqlite3") as conn:
        indexes = conn.execute("PRAGMA index_list(models)").fetchall()
    assert any(name == "ix_models_uuid" and unique for _, name, unique, *_ in indexes)
