import io

import pytest
from fastapi.testclient import TestClient

from app import db
from app.importer import clean_title, parse_renames, plan_import
from app.main import app

PATHS = [
    "3D Modelle/.DS_Store",
    "3D Modelle/Audi+A3+8l.3mf",
    "3D Modelle/1. zu drucken/Sterne+3er+Set.3mf",
    "3D Modelle/Autos/Opel Astra/Schale+Astra+L.3mf",
    "3D Modelle/Autos/Opel Astra/Schale+Astra+L.stl",
    "3D Modelle/Autos/Mazda 6e/Mazda-Logo.png",
    "3D Modelle/Autos/Mazda 6e/Charger - 6443111/README.txt",
    "3D Modelle/Autos/Mazda 6e/Charger - 6443111/files/Holster.stl",
    "3D Modelle/Autos/Mazda 6e/Charger - 6443111/images/a.jpg",
    "3D Modelle/lego-parts-model_files/Bricks/Brick 1x1.stl",
    "3D Modelle/lego-parts-model_files/info.pdf",
    "3D Modelle/Sontiges/!/geheim.3mf",
    "3D Modelle/Werkezug/Bosch/Halter.3mf",
    "3D Modelle/qrcode/base.stl",
    "3D Modelle/qrcode/text.stl",
]


def by_title(plan):
    return {m.title: m for m in plan.models}


def test_default_plan():
    plan = plan_import(PATHS)
    models = by_title(plan)
    assert set(models) == {
        "Audi A3 8l", "Sterne 3er Set", "Schale Astra L", "Charger",
        "lego-parts", "geheim", "Halter", "base", "text",
    }
    assert models["Audi A3 8l"].tags == []
    assert models["Sterne 3er Set"].status == "zu_drucken"
    assert models["Sterne 3er Set"].tags == []
    assert models["Schale Astra L"].tags == ["Autos", "Opel Astra"]
    assert len(models["Schale Astra L"].files) == 2
    assert models["Schale Astra L"].source_path == "Autos/Opel Astra/Schale+Astra+L.3mf"
    charger = models["Charger"]
    assert charger.tags == ["Autos", "Mazda 6e"]
    assert len(charger.files) == 3
    assert len(models["lego-parts"].files) == 2
    assert models["geheim"].tags == ["Sontiges"]  # "!" ist kein Tag
    assert plan.skipped == ["3D Modelle/Autos/Mazda 6e/Mazda-Logo.png"]
    auto = {f["path"] for f in plan.folders if f["auto_bundle"]}
    assert auto == {"Autos/Mazda 6e/Charger - 6443111", "lego-parts-model_files"}


def test_manual_bundles_and_renames():
    plan = plan_import(
        PATHS,
        bundles=["qrcode"],
        renames=parse_renames("Sontiges = Sonstiges\nwerkezug=Werkzeug\nBosch ="),
    )
    models = by_title(plan)
    assert len(models["qrcode"].files) == 2
    assert "Charger" not in models  # automatische Bündel wurden abgewählt
    assert models["Holster"].tags == ["Autos", "Mazda 6e", "Charger - 6443111", "files"]
    assert models["geheim"].tags == ["Sonstiges"]
    assert models["Halter"].tags == ["Werkzeug"]


def test_clean_title():
    assert clean_title("Car+Trash+Bag+Holder+2+-+3MF") == "Car Trash Bag Holder 2 - 3MF"
    assert clean_title("Large Scale LEGO Minifigure - 4681693") == "Large Scale LEGO Minifigure"
    assert clean_title("lego-parts-model_files") == "lego-parts"


def test_path_traversal_is_ignored():
    plan = plan_import(["x/../../etc/passwd.stl", "x/ok.stl"])
    assert [m.title for m in plan.models] == ["ok"]


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.reset_engine()
    with TestClient(app) as c:
        yield c
    db.reset_engine()


def test_import_api_roundtrip(client):
    plan = client.post("/api/import/plan", json={"paths": PATHS}).json()
    m = next(x for x in plan["models"] if x["title"] == "Schale Astra L")
    assert m["exists"] is False

    def send():
        return client.post(
            "/api/import/model",
            data={"source_path": m["source_path"], "title": m["title"],
                  "tags": ", ".join(m["tags"]), "status": m["status"]},
            files=[("files", ("Schale+Astra+L.3mf", io.BytesIO(b"3mf"))),
                   ("files", ("Schale+Astra+L.stl", io.BytesIO(b"stl")))],
        ).json()

    first = send()
    assert first["skipped"] is False
    assert send() == {"id": first["id"], "skipped": True, "reason": "path"}

    plan = client.post("/api/import/plan", json={"paths": PATHS}).json()
    m = next(x for x in plan["models"] if x["title"] == "Schale Astra L")
    assert m["exists"] is True

    page = client.get(f"/models/{first['id']}").text
    assert "Opel Astra" in page and "Schale+Astra+L.stl" in page


def test_import_page_renders(client):
    r = client.get("/import")
    assert r.status_code == 200
    assert "webkitdirectory" in r.text


def _import(client, source_path, files, title="X"):
    return client.post(
        "/api/import/model",
        data={"source_path": source_path, "title": title, "tags": "", "status": ""},
        files=[("files", (name, io.BytesIO(content))) for name, content in files],
    ).json()


def test_import_skips_moved_file_by_content(client):
    first = _import(client, "Alt/teil.3mf", [("teil.3mf", b"inhalt-a")])
    assert first["skipped"] is False
    # gleiche Datei, neuer Ordner und neuer Name
    moved = _import(client, "Neu/teil umbenannt.3mf", [("teil umbenannt.3mf", b"inhalt-a")])
    assert moved == {"id": first["id"], "skipped": True, "reason": "content"}
    # anderer Inhalt wird importiert
    other = _import(client, "Neu/anders.3mf", [("anders.3mf", b"inhalt-b")])
    assert other["skipped"] is False
    # Bilder zählen nicht: gleiche 3D-Datei mit neuem Foto ist trotzdem ein Duplikat
    again = _import(client, "Neu2/teil.3mf", [("teil.3mf", b"inhalt-a"), ("foto.jpg", b"\xff\xd8neu")])
    assert again["reason"] == "content"


def test_detail_shows_duplicates(client):
    a = client.post("/models", data={"title": "Eins"}, files=[("files", ("x.stl", io.BytesIO(b"same")))], follow_redirects=False)
    b = client.post("/models", data={"title": "Zwei"}, files=[("files", ("y.stl", io.BytesIO(b"same")))], follow_redirects=False)
    page = client.get(b.headers["location"]).text
    assert "Gleicher Inhalt auch hier" in page and "Eins" in page
    assert "Gleicher Inhalt" not in client.get("/models/new").text


def test_backfill_hashes_for_existing_files(client, tmp_path):
    import hashlib
    import sqlite3

    _import(client, "a.stl", [("a.stl", b"alt")])
    db.reset_engine()
    con = sqlite3.connect(tmp_path / "db.sqlite3")
    con.execute("UPDATE files SET sha256 = NULL")
    con.commit()
    con.close()
    client.get("/")  # Engine neu aufbauen -> Migration läuft
    con = sqlite3.connect(tmp_path / "db.sqlite3")
    assert con.execute("SELECT sha256 FROM files").fetchone()[0] == hashlib.sha256(b"alt").hexdigest()
