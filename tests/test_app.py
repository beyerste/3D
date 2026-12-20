import io

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.storage import parse_tags, safe_filename


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.reset_engine()
    with TestClient(app) as c:
        yield c
    db.reset_engine()


def upload(client, files, **fields):
    return client.post(
        "/models",
        data=fields,
        files=[("files", (name, io.BytesIO(content), "application/octet-stream")) for name, content in files],
        follow_redirects=False,
    )


def test_index_empty(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Noch keine Modelle" in r.text


def test_create_and_view_model(client):
    r = upload(
        client,
        [("halter.stl", b"solid test\nendsolid test\n"), ("foto.jpg", b"\xff\xd8\xff")],
        title="Ladekabelhalter",
        description="Für den Mazda",
        tags="Autos, Mazda 6e, autos",
        status="zu_drucken",
    )
    assert r.status_code == 303
    detail_url = r.headers["location"]

    page = client.get(detail_url).text
    assert "Ladekabelhalter" in page
    assert "Für den Mazda" in page
    assert page.count('class="tag"') == 2  # "autos" ist ein Duplikat
    assert "zu drucken" in page
    assert "3D-Modell" in page and "Bild" in page

    index = client.get("/").text
    assert "Ladekabelhalter" in index


def test_tags_are_shared_between_models(client):
    upload(client, [("a.stl", b"a")], tags="Küche")
    upload(client, [("b.3mf", b"b")], tags="küche, Bad")
    tags = client.get("/api/tags").json()["tags"]
    assert [(t["name"], t["count"]) for t in tags] == [("Bad", 1), ("Küche", 2)]


def test_title_defaults_to_filename(client):
    r = upload(client, [("Schrankknopf rund.3mf", b"x")])
    page = client.get(r.headers["location"]).text
    assert "<h1>Schrankknopf rund</h1>" in page


def test_download_returns_original_bytes(client):
    upload(client, [("teil.stl", b"solid x\nendsolid x\n")])
    r = client.get("/files/1/download")
    assert r.status_code == 200
    assert r.content == b"solid x\nendsolid x\n"
    assert "teil.stl" in r.headers["content-disposition"]


def test_same_filename_twice_is_kept(client):
    upload(client, [("teil.stl", b"eins"), ("teil.stl", b"zwei")])
    assert client.get("/files/1/download").content == b"eins"
    assert client.get("/files/2/download").content == b"zwei"


def test_upload_without_file_shows_error(client):
    r = client.post("/models", data={"title": "Leer"})
    assert r.status_code == 400
    assert "mindestens eine Datei" in r.text


def test_missing_model_and_file_404(client):
    assert client.get("/models/99").status_code == 404
    assert client.get("/files/99/download").status_code == 404


def test_safe_filename_strips_paths():
    assert safe_filename("../../etc/passwd") == "passwd"
    assert safe_filename("C:\\x\\Böser Name?.stl") == "Böser Name_.stl"
    assert safe_filename(".hidden") == "hidden"


def test_parse_tags():
    assert parse_tags(" Autos ,  Mazda   MX5, autos,,") == ["Autos", "Mazda MX5"]


def test_assets_use_relative_urls(client):
    # Hinter einem HTTPS-Reverse-Proxy dürfen keine absoluten http://-Adressen entstehen
    page = client.get("/", headers={"host": "3d.example.de"}).text
    assert 'href="/static/style.css?v=' in page
    assert "http://" not in page


def test_static_files_are_revalidated(client):
    response = client.get("/static/viewer.js")
    assert response.headers["cache-control"] == "no-cache"


def test_index_shows_file_types(client):
    upload(client, [("teil.3mf", b"x"), ("teil.STL", b"y"), ("foto.jpg", b"\xff\xd8\xff")], title="Mix")
    index = client.get("/").text
    assert '<span class="file-type file-type-3mf">3MF</span><span class="file-type file-type-stl">STL</span>' in index
    assert ">JPG<" not in index


def test_version_im_footer(client):
    from app import __version__

    resp = client.get("/")
    assert f"Version {__version__}" in resp.text
