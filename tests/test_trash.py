"""Papierkorb: löschen, wiederherstellen, endgültig löschen."""

import io
import re
from datetime import datetime, timedelta, timezone

from app import db
from app.models import Model
from tests.helpers import internal_id
from tests.test_rights import clients, create  # noqa: F401


def test_delete_and_restore(clients, tmp_path):
    _, anna, _ = clients
    mid = create(anna, "Halter", tags="Küche")
    file_id = int(re.search(r"/files/(\d+)/download", anna.get(f"/models/{mid}").text).group(1))
    anna.post(f"/models/{mid}/gedruckt")
    anna.post(f"/models/{mid}/delete")
    assert "Halter" not in anna.get("/?sort=az").text
    for url in (f"/models/{mid}", f"/models/{mid}/edit", f"/models/{mid}/preview", f"/files/{file_id}/download"):
        assert anna.get(url).status_code == 404, url
    assert anna.post("/api/models/bulk", json={"ids": [mid], "status": ""}).json() == {"updated": 0, "skipped": 0}
    page = anna.get("/papierkorb").text
    assert "Halter" in page and "noch 30 Tage" in page

    r = anna.post(f"/papierkorb/{mid}/wiederherstellen")
    assert r.status_code == 200 and "Küche" in r.text and "gelungen" in r.text
    assert anna.get(f"/files/{file_id}/download").status_code == 200
    assert "Der Papierkorb ist leer" in anna.get("/papierkorb").text


def test_signed_link_dies_with_delete(clients):
    _, anna, _ = clients
    r = anna.post("/models", data={"title": "P"}, files=[("files", ("p.3mf", io.BytesIO(b"x")))], follow_redirects=False)
    mid = r.headers["location"].rsplit("/", 1)[1]
    url = anna.post("/api/files/1/link").json()["url"]
    assert anna.get(url).status_code == 200
    anna.post(f"/models/{mid}/delete")
    assert anna.get(url).status_code == 404


def test_rights(clients):
    admin, anna, ben = clients
    mid, secret = create(anna, "Annas"), create(anna, "Geheim")
    anna.post("/api/models/bulk", json={"ids": [secret], "private": True})
    for i in (mid, secret):
        anna.post(f"/models/{i}/delete")
    assert "Annas" not in ben.get("/papierkorb").text
    page = admin.get("/papierkorb").text
    assert "Annas" in page and "Geheim" not in page
    for action in ("wiederherstellen", "loeschen"):
        assert ben.post(f"/papierkorb/{mid}/{action}").status_code == 403
        assert admin.post(f"/papierkorb/{secret}/{action}").status_code == 404
    # „Leeren“ löscht nur, was man selbst sieht
    admin.post("/papierkorb/leeren")
    page = anna.get("/papierkorb").text
    assert "Geheim" in page and "Annas" not in page


def test_active_models_cannot_be_purged(clients):
    _, anna, _ = clients
    mid = create(anna, "Aktiv")
    assert anna.post(f"/papierkorb/{mid}/loeschen").status_code == 404
    anna.post("/papierkorb/leeren")
    assert anna.get(f"/models/{mid}").status_code == 200


def test_expired_models_are_purged(clients, tmp_path):
    _, anna, _ = clients
    models = create(anna, "Alt"), create(anna, "Frisch")
    old, recent = map(internal_id, models)
    for mid in models:
        anna.post(f"/models/{mid}/delete")
    with db.open_session() as session:
        now = datetime.now(timezone.utc)
        session.get(Model, old).deleted_at = now - timedelta(days=31)
        session.get(Model, recent).deleted_at = now - timedelta(days=29)
        session.commit()
    assert "noch 1 Tag<" in anna.get("/papierkorb").text
    with db.open_session() as session:
        assert session.get(Model, old) is None and session.get(Model, recent) is not None
    assert not (tmp_path / "files" / str(old)).exists() and (tmp_path / "files" / str(recent)).exists()


def test_reimport_of_trashed_model(clients):
    admin, _, _ = clients

    def do_import():
        return admin.post(
            "/api/import/model",
            data={"source_path": "Deko/vase.stl", "title": "Vase"},
            files=[("files", ("vase.stl", io.BytesIO(b"solid vase\nendsolid\n")))],
        ).json()

    first = do_import()
    assert do_import()["skipped"] is True
    admin.post(f"/models/{first['id']}/delete")
    plan = admin.post("/api/import/plan", json={"paths": ["3D/Deko/vase.stl"]}).json()
    assert plan["models"][0]["exists"] is False
    second = do_import()
    assert second["skipped"] is False and second["id"] != first["id"]
    # Das alte lässt sich trotzdem noch wiederherstellen
    assert admin.post(f"/papierkorb/{first['id']}/wiederherstellen").status_code == 200
