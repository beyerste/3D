import io
import time
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from app import db
from app.auth import FILE_LINK_SECONDS, make_file_link_token
from app.main import app


@pytest.fixture()
def clients(tmp_path, monkeypatch):
    """Angemeldeter Client und ein Client ohne Anmeldung (wie Bambu Studio)."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("APP_USER", "stefan")
    monkeypatch.setenv("APP_PASSWORD", "geheim")
    db.reset_engine()
    with TestClient(app) as user, TestClient(app) as anon:
        r = user.post("/login", data={"username": "stefan", "password": "geheim", "next": "/"}, follow_redirects=False)
        assert r.status_code == 303
        yield user, anon
    db.reset_engine()


def _upload(client, name, content):
    r = client.post(
        "/models",
        data={"title": "Halter"},
        files=[("files", (name, io.BytesIO(content), "application/octet-stream"))],
        follow_redirects=False,
    )
    assert r.status_code == 303
    return r.headers["location"]


def _file_id(client, detail_url):
    page = client.get(detail_url).text
    marker = 'data-bambu-file="'
    assert marker in page
    return int(page.split(marker, 1)[1].split('"', 1)[0])


def test_link_works_without_login(clients):
    user, anon = clients
    file_id = _file_id(user, _upload(user, "Cell Spool Winder.3mf", b"PK-3mf-inhalt"))

    assert anon.get(f"/files/{file_id}/download", follow_redirects=False).status_code == 303  # Login nötig

    data = user.post(f"/api/files/{file_id}/link").json()
    assert data["name"] == "Cell Spool Winder.3mf"
    assert unquote(data["url"]).endswith("/Cell Spool Winder.3mf")
    r = anon.get(data["url"])
    assert r.status_code == 200
    assert r.content == b"PK-3mf-inhalt"


def test_link_tolerates_name_suffix(clients):
    # Falls Bambu Studio den „&name=“-Zusatz doch mitschickt, landet er im (ignorierten) Namensteil.
    user, anon = clients
    file_id = _file_id(user, _upload(user, "a.3mf", b"x"))
    url = user.post(f"/api/files/{file_id}/link").json()["url"]
    assert anon.get(url + "&name=a.3mf").status_code == 200


def test_link_rejects_bad_or_expired_token(clients):
    user, anon = clients
    file_id = _file_id(user, _upload(user, "a.3mf", b"x"))
    expires, sig = make_file_link_token(file_id)
    assert anon.get(f"/link/{file_id}/{expires}/{'0' * 64}/a.3mf").status_code == 404
    assert anon.get(f"/link/{file_id + 1}/{expires}/{sig}/a.3mf").status_code == 404
    old_expires, old_sig = make_file_link_token(file_id, now=time.time() - FILE_LINK_SECONDS - 5)
    assert anon.get(f"/link/{file_id}/{old_expires}/{old_sig}/a.3mf").status_code == 404


def test_link_only_for_3mf_and_logged_in(clients):
    user, anon = clients
    detail = _upload(user, "halter.stl", b"solid x\nendsolid x\n")
    assert "data-bambu-file" not in user.get(detail).text
    assert anon.post("/api/files/1/link").status_code == 401
    assert user.post("/api/files/1/link").status_code == 404
