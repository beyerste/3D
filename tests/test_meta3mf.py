import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.meta3mf import html_to_text, list_3mf_images, read_3mf_meta

PNG = b"\x89PNG\r\n\x1a\nplate"
WEBP = b"RIFF0000WEBPfoto"

# So speichert Bambu Studio die MakerWorld-Beschreibung: HTML, zusätzlich escaped
DESCRIPTION = "&amp;lt;p&amp;gt;Halter f&#252;r &amp;lt;strong&amp;gt;Kabel&amp;lt;/strong&amp;gt;&amp;lt;/p&amp;gt;" \
    "&amp;lt;ul&amp;gt;&amp;lt;li&amp;gt;&amp;lt;p&amp;gt;stabil&amp;lt;/p&amp;gt;&amp;lt;/li&amp;gt;" \
    "&amp;lt;li&amp;gt;klein&amp;lt;/li&amp;gt;&amp;lt;/ul&amp;gt;"


def make_bambu_3mf(title="Kabelhalter &amp;amp; Clip", description=DESCRIPTION, extruders=("2",)) -> bytes:
    model = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter">\n'
        f' <metadata name="Title">{title}</metadata>\n'
        f' <metadata name="Description">{description}</metadata>\n'
        ' <metadata name="Designer">jemand</metadata>\n'
        " <resources></resources>\n</model>"
    )
    objects = "".join(
        f'<object id="{i}"><metadata key="name" value="Teil"/><metadata key="extruder" value="{e}"/></object>'
        for i, e in enumerate(extruders)
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", model)
        zf.writestr("Metadata/project_settings.config", json.dumps({"filament_type": ["PLA", "PETG", "TPU"]}))
        zf.writestr("Metadata/model_settings.config", f"<config>{objects}</config>")
        zf.writestr("Metadata/plate_1.png", PNG)
        zf.writestr("Metadata/plate_1_small.png", PNG)
        zf.writestr("Metadata/pick_1.png", PNG)
        zf.writestr("Metadata/plate_2.png", PNG)
        zf.writestr("Auxiliaries/Model Pictures/foto.webp", WEBP)
    return buf.getvalue()


def test_read_meta(tmp_path):
    path = tmp_path / "a.3mf"
    path.write_bytes(make_bambu_3mf())
    meta = read_3mf_meta(path)
    assert meta.title == "Kabelhalter & Clip"
    assert meta.description == "Halter für Kabel\n\n• stabil\n• klein"
    assert meta.filaments == ["PETG"]  # nur der genutzte Slot


def test_filaments_default_slot_and_sliced(tmp_path):
    path = tmp_path / "a.3mf"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model><resources/></model>")
        zf.writestr("Metadata/project_settings.config", json.dumps({"filament_type": ["PLA", "PETG"]}))
        zf.writestr("Metadata/model_settings.config", '<config><object id="1"></object></config>')
    path.write_bytes(buf.getvalue())
    assert read_3mf_meta(path).filaments == ["PLA"]

    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr("Metadata/slice_info.config", '<config><filament id="2" type="PETG" used_g="5"/></config>')
    assert read_3mf_meta(path).filaments == ["PETG"]


def test_prusa_filaments(tmp_path):
    path = tmp_path / "p.3mf"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("3D/3dmodel.model", '<model><metadata name="Title">Box</metadata><resources/></model>')
        zf.writestr("Metadata/Slic3r_PE.config", "; filament_type = PETG;PETG;ASA\n")
    meta = read_3mf_meta(path)
    assert meta.title == "Box" and meta.filaments == ["PETG", "ASA"]


def test_broken_file(tmp_path):
    path = tmp_path / "kaputt.3mf"
    path.write_bytes(b"kein zip")
    assert read_3mf_meta(path).title == ""
    assert list_3mf_images(path) == []


def test_images(tmp_path):
    path = tmp_path / "a.3mf"
    path.write_bytes(make_bambu_3mf())
    assert [i["name"] for i in list_3mf_images(path)] == [
        "Metadata/plate_1.png", "Metadata/plate_2.png", "Auxiliaries/Model Pictures/foto.webp",
    ]


def test_html_to_text_skips_boost_block():
    assert html_to_text("<boostme><boosttitle>Boost</boosttitle></boostme><p>A&amp;nbsp;B</p>") == "A B"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.reset_engine()
    with TestClient(app) as c:
        yield c
    db.reset_engine()


def upload(client, name, content, **data):
    r = client.post("/models", data=data, files=[("files", (name, io.BytesIO(content)))], follow_redirects=False)
    return r.headers["location"].rsplit("/", 1)[1]


def test_upload_takes_title_description_and_filament(client):
    model_id = upload(client, "Kabel+Halter.3mf", make_bambu_3mf())
    page = client.get(f"/models/{model_id}").text
    assert "<h1>Kabelhalter &amp; Clip</h1>" in page
    assert "Halter für Kabel" in page
    assert ">PETG</a>" in page
    # eingebettete Bilder
    assert page.count('<img src="/files/1/bild?name=') == 3
    r = client.get("/files/1/bild?name=Metadata/plate_2.png")
    assert r.status_code == 200 and r.content == PNG and r.headers["content-type"] == "image/png"
    r = client.get("/files/1/bild?name=Auxiliaries/Model%20Pictures/foto.webp")
    assert r.headers["content-type"] == "image/webp"
    assert client.get("/files/1/bild?name=3D/3dmodel.model").status_code == 404


def test_upload_keeps_own_title_and_description(client):
    model_id = upload(client, "x.3mf", make_bambu_3mf(), title="Mein Titel", description="Meins")
    page = client.get(f"/models/{model_id}").text
    assert "<h1>Mein Titel</h1>" in page and "Meins" in page and "Halter für Kabel" not in page


def test_import_takes_metadata(client):
    r = client.post(
        "/api/import/model",
        data={"source_path": "Küche/Kabel+Halter.3mf", "title": "Kabel Halter", "tags": "Küche"},
        files=[("files", ("Kabel+Halter.3mf", io.BytesIO(make_bambu_3mf())))],
    )
    model_id = r.json()["id"]
    page = client.get(f"/models/{model_id}").text
    assert "<h1>Kabelhalter &amp; Clip</h1>" in page and ">Küche</a>" in page and ">PETG</a>" in page


def test_backfill_existing_models(client, monkeypatch):
    import app.main as main

    # Wie vor dieser Änderung: ohne 3MF-Übernahme hochladen
    with monkeypatch.context() as m:
        m.setattr(main, "_apply_3mf_meta", lambda *a, **k: False)
        plain = upload(client, "Kabel+Halter.3mf", make_bambu_3mf())
        own = upload(client, "y.3mf", make_bambu_3mf(), title="Eigener Titel")
    assert "<h1>Kabel+Halter</h1>" in client.get(f"/models/{plain}").text

    r = client.post("/import/3mf-daten", follow_redirects=False)
    assert r.status_code == 303 and "2%20Modelle" in r.headers["location"]
    assert "<h1>Kabelhalter &amp; Clip</h1>" in client.get(f"/models/{plain}").text
    page = client.get(f"/models/{own}").text
    assert "<h1>Eigener Titel</h1>" in page and "Halter für Kabel" in page and ">PETG</a>" in page

    # Einzeln erzwingen
    client.post(f"/models/{own}/3mf-daten")
    assert "<h1>Kabelhalter &amp; Clip</h1>" in client.get(f"/models/{own}").text


def test_filaments_separate_from_tags(client):
    model_id = upload(client, "a.3mf", make_bambu_3mf(), tags="Küche")
    page = client.get(f"/models/{model_id}").text
    assert 'class="filament" href="/?sort=az&filament=PETG"' in page
    assert [t["name"] for t in client.get("/api/tags").json()["tags"]] == ["Küche"]

    other = upload(client, "b.stl", b"solid x\nendsolid x\n")
    listing = client.get("/?sort=az").text
    assert "filament=PETG\"><span class=\"side-name\">PETG</span><span class=\"count\">1</span>" in listing
    filtered = client.get("/?sort=az&filament=petg").text
    assert f'data-id="{model_id}"' in filtered and f'data-id="{other}"' not in filtered

    # Bearbeiten
    client.post(f"/models/{model_id}/edit", data={"title": "A", "filaments": "pla, Petg-CF", "tags": "Küche"})
    page = client.get(f"/models/{model_id}").text
    assert ">PLA</a>" in page and ">PETG-CF</a>" in page and ">PETG</a>" not in page


def test_migration_moves_filament_tags(tmp_path, monkeypatch):
    import sqlite3

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.reset_engine()
    db.get_engine()
    db.reset_engine()
    con = sqlite3.connect(tmp_path / "db.sqlite3")
    con.execute("ALTER TABLE models DROP COLUMN filaments")
    con.execute("INSERT INTO models (id, uuid, title, description, status, created_at) VALUES (1, 'x', 'X', '', '', '2026-01-01')")
    con.executemany("INSERT INTO tags (id, name, key) VALUES (?, ?, ?)", [(1, "PLA", "pla"), (2, "PETG", "petg"), (3, "Deko", "deko")])
    con.executemany("INSERT INTO model_tags VALUES (1, ?)", [(1,), (2,), (3,)])
    con.commit()
    con.close()

    db.get_engine()
    with db.open_session() as session:
        from app.models import Model

        model = session.get(Model, 1)
        assert model.filament_list == ["PLA", "PETG"]
        assert [t.name for t in model.tags] == ["Deko"]
    db.reset_engine()
