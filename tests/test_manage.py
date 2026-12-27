import io

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from tests.helpers import internal_id


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    db.reset_engine()
    with TestClient(app) as c:
        c.data_dir = tmp_path
        yield c
    db.reset_engine()


def create(client, title, tags="", status="", name="teil.stl", content=b"solid\nendsolid\n", description=""):
    r = client.post(
        "/models",
        data={"title": title, "tags": tags, "status": status, "description": description},
        files=[("files", (name, io.BytesIO(content)))],
        follow_redirects=False,
    )
    return r.headers["location"].rsplit("/", 1)[1]


def titles(html):
    import re
    return re.findall(r'class="card-title">([^<]+)<', html)


def test_search_and_filters(client):
    create(client, "Ladekabelhalter", "Autos, Mazda 6e", description="Für den Mennekes-Stecker")
    create(client, "Schlüsselanhänger", "Autos, Mazda MX5", status="zu_drucken")
    create(client, "Lappenhalter", "Küche", name="Lappen+Halter.3mf")

    assert set(titles(client.get("/?q=halter").text)) == {"Ladekabelhalter", "Lappenhalter"}
    assert titles(client.get("/?q=mennekes").text) == ["Ladekabelhalter"]
    assert titles(client.get("/?q=lappen halter").text) == ["Lappenhalter"]  # Dateiname mit +
    assert set(titles(client.get("/?tag=Autos").text)) == {"Ladekabelhalter", "Schlüsselanhänger"}
    assert titles(client.get("/?tag=autos&tag=Mazda+MX5").text) == ["Schlüsselanhänger"]
    assert titles(client.get("/?status=zu_drucken").text) == ["Schlüsselanhänger"]
    page = client.get("/?tag=Autos").text
    assert "2 von 3 Modellen" in page
    assert "Mazda 6e" in page and "Küche" not in page  # Facetten nur aus Treffern


def test_umlaut_normalization(client):
    nfd = "Ku\u0308che"  # so liefert macOS manche Ordnernamen
    create(client, "A", nfd)
    create(client, "B", "Küche")
    assert set(titles(client.get("/?tag=Küche").text)) == {"A", "B"}


def test_edit_model(client):
    model_id = create(client, "Alt", "Eins")
    r = client.post(
        f"/models/{model_id}/edit",
        data={"title": "Neu", "description": "Text", "tags": "Zwei", "status": "gedruckt"},
        files=[("files", ("foto.jpg", io.BytesIO(b"\xff\xd8x")))],
        follow_redirects=False,
    )
    assert r.status_code == 303
    page = client.get(f"/models/{model_id}").text
    assert "<h1>Neu</h1>" in page and "Text" in page and "Zwei" in page and "foto.jpg" in page
    assert "Eins" not in client.get("/api/tags").text  # verwaister Tag entfernt

    # Datei entfernen
    r = client.post(
        f"/models/{model_id}/edit",
        data={"title": "Neu", "tags": "Zwei", "remove_files": "2"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "foto.jpg" not in client.get(f"/models/{model_id}").text
    assert not list((client.data_dir / "files" / str(internal_id(model_id))).glob("foto*"))


def test_edit_validation(client):
    model_id = create(client, "X")
    r = client.post(f"/models/{model_id}/edit", data={"title": "X", "remove_files": "1"})
    assert r.status_code == 400 and "mindestens eine Datei" in r.text
    r = client.post(f"/models/{model_id}/edit", data={"title": "  "})
    assert r.status_code == 400


def test_delete_model(client):
    model_id = create(client, "Weg", "Temp")
    assert "endgültig" in client.get(f"/models/{model_id}/delete").text
    r = client.post(f"/models/{model_id}/delete", follow_redirects=False)
    assert r.status_code == 303
    assert client.get(f"/models/{model_id}").status_code == 404
    assert "Temp" not in client.get("/api/tags").text
    # Die Dateien verschwinden erst mit dem endgültigen Löschen
    folder = client.data_dir / "files" / str(internal_id(model_id))
    assert folder.exists()
    client.post(f"/papierkorb/{model_id}/loeschen")
    assert not folder.exists()


def test_sorting(client):
    for title in ["teil 10", "Zange", "Teil 2", "Ärmel", "adapter"]:
        create(client, title)
    assert titles(client.get("/").text) == ["adapter", "Ärmel", "Teil 2", "teil 10", "Zange"]
    assert titles(client.get("/?sort=neu").text) == ["adapter", "Ärmel", "Teil 2", "Zange", "teil 10"]  # zuletzt angelegt zuerst


def test_tile_shows_collection_badge_instead_of_file_count(client):
    def upload(title, names):
        client.post(
            "/models",
            data={"title": title},
            files=[("files", (n, io.BytesIO(b"solid\nendsolid\n"))) for n in names],
            follow_redirects=False,
        )

    upload("Einzelteil", ["teil.3mf", "teil.stl", "foto.jpg"])
    upload("Bausatz", ["deckel.stl", "boden.stl"])
    html = client.get("/").text
    assert "Dateien</p>" not in html and "1 Datei<" not in html
    assert html.count('class="collection-badge"') == 1
    bausatz = html.split('data-title="Bausatz"')[1].split("</li>")[0]
    assert "Sammlung" in bausatz


def test_edit_can_clear_optional_fields(client):
    r = client.post(
        "/models", files=[("files", ("a.stl", b"a"))], follow_redirects=False,
        data={"title": "Halter", "source_url": "https://makerworld.com/models/1", "license": "CC0"},
    )
    url = r.headers["location"]
    client.post(url + "/edit", data={"title": "Halter", "filaments": "PETG", "grams": "12"})
    page = client.get(url).text
    assert "makerworld.com" in page and "CC0" in page  # nicht mitgeschickt = unverändert
    assert 'filament=PETG' in page and "von Hand eingetragen" in page

    client.post(url + "/edit", data={"title": "Halter", "filaments": "", "source_url": "", "license": "", "grams": ""})
    page = client.get(url).text
    for text in ("makerworld.com", "CC0", 'filament=PETG', "von Hand eingetragen"):
        assert text not in page
