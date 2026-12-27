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


def create(client, title, tags="", files=None, description="", status=""):
    files = files or [(f"{title}.stl", title.encode())]
    r = client.post(
        "/models",
        data={"title": title, "tags": tags, "description": description, "status": status},
        files=[("files", (n, io.BytesIO(c))) for n, c in files],
        follow_redirects=False,
    )
    return r.headers["location"].rsplit("/", 1)[1]


def tag_names(client, model_id=None):
    if model_id is None:
        return {t["name"]: t["count"] for t in client.get("/api/tags").json()["tags"]}
    return client.post(f"/api/models/{model_id}/tags", json={"tags": []}).json()


def test_set_tags_api(client):
    m = create(client, "A", "Alt")
    r = client.post(f"/api/models/{m}/tags", json={"tags": ["Küche", "küche", " Halter "]})
    assert r.json() == {"tags": ["Küche", "Halter"]}
    assert tag_names(client) == {"Halter": 1, "Küche": 1}  # "Alt" ist verwaist und weg


def test_bulk_add_remove_status(client):
    a, b, c = create(client, "A", "X"), create(client, "B", "X, Y"), create(client, "C")
    r = client.post("/api/models/bulk", json={"ids": [a, b], "add_tags": ["Neu"], "remove_tags": ["x"]})
    assert r.json() == {"updated": 2, "skipped": 0}
    assert tag_names(client) == {"Neu": 2, "Y": 1}
    client.post("/api/models/bulk", json={"ids": [a, c], "status": "gedruckt"})
    page = client.get("/?status=gedruckt").text
    assert page.count('class="card"') == 2
    assert client.post("/api/models/bulk", json={"ids": [a], "status": "quatsch"}).status_code == 400


def test_merge_models(client):
    a = create(client, "Teil A", "Autos", description="Erster", status="zu_drucken")
    b = create(client, "Teil B", "Mazda, autos", files=[("b.stl", b"bbb"), ("foto.jpg", b"\xff\xd8x")], description="Zweiter")
    c = create(client, "Teil C", "", files=[("Teil A.stl", b"ccc")])  # gleicher Dateiname wie in A
    folder = client.data_dir / "files" / str(internal_id(a))
    assert folder.exists()
    r = client.post("/api/models/merge", json={"ids": [a, b, c], "target_id": b})
    assert r.json() == {"id": b}
    assert client.get(f"/models/{a}").status_code == 404
    assert client.get(f"/models/{c}").status_code == 404
    page = client.get(f"/models/{b}").text
    for name in ("Teil A.stl", "Teil A (2).stl", "b.stl", "foto.jpg"):
        assert name in page
    assert "Erster" in page and "Zweiter" in page and "zu drucken" in page
    assert tag_names(client) == {"Autos": 1, "Mazda": 1}
    assert not folder.exists()
    # Dateien sind noch abrufbar
    ids = [int(x) for x in __import__("re").findall(r"/files/(\d+)/download", page)]
    contents = {client.get(f"/files/{i}/download").content for i in ids}
    assert {b"Teil A", b"ccc", b"bbb"} <= contents


def test_merge_validation(client):
    a = create(client, "A")
    assert client.post("/api/models/merge", json={"ids": [a], "target_id": a}).status_code == 400
    assert client.post("/api/models/merge", json={"ids": [a, "gibt-es-nicht"], "target_id": "auch-nicht"}).status_code == 400


def test_rename_merge_delete_tag(client):
    create(client, "A", "Sontiges")
    create(client, "B", "Sonstiges")
    create(client, "C", "Werkezug")
    tags = {t["name"]: t["id"] for t in client.get("/api/tags").json()["tags"]}

    r = client.post(f"/tags/{tags['Werkezug']}/rename", data={"name": "Werkzeug"})
    assert "heißt jetzt" in r.text
    r = client.post(f"/tags/{tags['Sontiges']}/rename", data={"name": "sonstiges"}, follow_redirects=True)
    assert "zusammengeführt" in r.text
    assert tag_names(client) == {"Sonstiges": 2, "Werkzeug": 1}

    r = client.post(f"/tags/{tags['Werkezug']}/delete", follow_redirects=True)
    assert "gelöscht" in r.text
    assert tag_names(client) == {"Sonstiges": 2}
    assert client.get("/").text.count('class="card"') == 3  # Modelle bleiben


def test_tags_page_and_editor_assets(client):
    create(client, "A", "Küche")
    assert "Küche" in client.get("/tags").text
    assert client.get("/static/tags.js").status_code == 200
    assert "data-tag-input" in client.get("/models/new").text


def test_filter_untagged(client):
    create(client, "Mit Tag", tags="Deko")
    create(client, "Ohne Tag A")
    create(client, "Ohne Tag B")
    page = client.get("/").text
    assert "Ohne Tags</span><span class=\"count\">2</span>" in page

    page = client.get("/?notags=1").text
    assert "Ohne Tag A" in page and "Ohne Tag B" in page
    assert "Mit Tag" not in page
    assert "2 von 3 Modellen" in page
    assert "Ohne Tags</span><span class=\"side-x\">×</span>" in page

    # zusammen mit Suche
    page = client.get("/?notags=1&q=B").text
    assert "Ohne Tag B" in page and "Ohne Tag A" not in page

    # ein gewählter Tag hat Vorrang
    page = client.get("/?notags=1&tag=Deko").text
    assert "Mit Tag" in page and "Ohne Tag A" not in page


def test_overview_remembers_filters(client):
    a = create(client, "Halter A", "Küche, Halter")
    create(client, "Deko B", "Deko")
    assert "Deko B" in client.get("/").text  # ohne gespeicherte Filter: alles
    client.get("/?sort=az&tag=Küche&tag=Halter")
    client.get(f"/models/{a}")  # Druckvorlage öffnen
    r = client.get("/", follow_redirects=False)  # „Zur Übersicht“ / Logo
    assert r.status_code == 303 and r.headers["location"] == "/?sort=az&tag=K%C3%BCche&tag=Halter"
    page = client.get("/").text
    assert "Halter A" in page and "Deko B" not in page
    # Filter zurücksetzen / letzten Tag entfernen setzt bewusst neu
    page = client.get("/?sort=az").text
    assert "Deko B" in page
    assert client.get("/", follow_redirects=False).status_code == 303
    assert "Deko B" in client.get("/").text
