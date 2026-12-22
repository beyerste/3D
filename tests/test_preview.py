import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.thumbnails import PNG_SIGNATURE

PNG = PNG_SIGNATURE + b"fake-png-body"


def make_3mf(with_thumbnail=True) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        if with_thumbnail:
            zf.writestr("Metadata/plate_1.png", PNG)
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.reset_engine()
    with TestClient(app) as c:
        yield c
    db.reset_engine()


def upload(client, name, content):
    r = client.post("/models", files=[("files", (name, io.BytesIO(content)))], follow_redirects=False)
    return int(r.headers["location"].rsplit("/", 1)[1])


def test_3mf_thumbnail_is_extracted_on_upload(client):
    model_id = upload(client, "halter.3mf", make_3mf())
    r = client.get(f"/models/{model_id}/preview")
    assert r.status_code == 200 and r.content == PNG
    assert f'/models/{model_id}/preview' in client.get("/").text


def test_photo_is_preferred_over_thumbnail(client):
    r = client.post(
        "/models",
        files=[("files", ("a.3mf", io.BytesIO(make_3mf()))), ("files", ("foto.jpg", io.BytesIO(b"\xff\xd8jpeg")))],
        follow_redirects=False,
    )
    model_id = int(r.headers["location"].rsplit("/", 1)[1])
    assert client.get(f"/models/{model_id}/preview").content == b"\xff\xd8jpeg"


def test_missing_thumbnails_and_upload(client):
    stl_id = upload(client, "teil.stl", b"solid x\nendsolid x\n")
    plain_3mf = upload(client, "ohne.3mf", make_3mf(with_thumbnail=False))
    assert client.get(f"/models/{stl_id}/preview").status_code == 404

    missing = client.get("/api/thumbnails/missing").json()["models"]
    assert {m["id"] for m in missing} == {stl_id, plain_3mf}

    assert client.post(f"/api/models/{stl_id}/thumbnail", content=b"not a png").status_code == 400
    assert client.post(f"/api/models/{stl_id}/thumbnail", content=PNG).status_code == 204
    assert client.get(f"/models/{stl_id}/preview").content == PNG
    missing = client.get("/api/thumbnails/missing").json()["models"]
    assert [m["id"] for m in missing] == [plain_3mf]


def test_rest_shows_tiles_without_thumbnail(client):
    stl_id = upload(client, "teil.stl", b"solid x\nendsolid x\n")
    step_id = upload(client, "gehaeuse.step", b"ISO-10303")
    rest = client.get("/thumbnails/rest").text
    assert f'data-id="{stl_id}"' in rest and f'data-id="{step_id}"' in rest
    assert rest.count("Keine Datei, aus der") == 1  # nur STEP lässt sich nicht rendern

    client.post(f"/api/models/{stl_id}/thumbnail", content=PNG)
    rest = client.get("/thumbnails/rest").text
    assert f'data-id="{stl_id}"' not in rest and f'data-id="{step_id}"' in rest

    client.post(f"/api/models/{step_id}/thumbnail", content=PNG)
    assert "card" not in client.get("/thumbnails/rest").text


def test_detail_page_has_viewer(client):
    model_id = upload(client, "teil.stl", b"solid x\nendsolid x\n")
    page = client.get(f"/models/{model_id}").text
    assert 'id="viewer"' in page
    assert 'data-needs-thumbnail="true"' in page
    assert client.get("/static/viewer.js").status_code == 200
    assert client.get("/static/vendor/three/examples/jsm/loaders/3MFLoader.js").status_code == 200


def test_no_viewer_for_other_files(client):
    model_id = upload(client, "teil.step", b"ISO-10303")
    assert 'id="viewer"' not in client.get(f"/models/{model_id}").text


def test_view_file_is_inline(client):
    model_id = upload(client, "teil.stl", b"solid x\nendsolid x\n")
    r = client.get("/files/1/view")
    assert r.status_code == 200
    assert "attachment" not in r.headers.get("content-disposition", "")
    assert model_id == 1


def test_detail_shows_preview_image_before_3d(client):
    model_id = upload(client, "halter.3mf", make_3mf())
    page = client.get(f"/models/{model_id}").text
    assert 'id="viewer-poster"' in page
    assert f'src="/models/{model_id}/preview"' in page
    # three.js wird erst bei Bedarf nachgeladen
    assert 'import("/static/viewer.js?v=' in page
    assert 'from "/static/viewer.js"' not in page


def test_detail_without_preview_loads_3d_directly(client):
    model_id = upload(client, "teil.stl", b"solid x\nendsolid x\n")
    assert 'id="viewer-poster"' not in client.get(f"/models/{model_id}").text
