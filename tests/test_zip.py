"""Alle Dateien eines Modells als ZIP."""

import io
import zipfile

from tests.helpers import internal_id, uuid_of
from tests.test_rights import clients, create  # noqa: F401


def test_zip_contains_all_files(clients):
    _, anna, _ = clients
    big = bytes(range(256)) * 12000  # größer als ein Lesestück
    contents = {"Deckel ö.stl": b"solid\n" * 500_000, "boden.3mf": big, "foto.jpg": b"bild"}
    r = anna.post(
        "/models", data={"title": "Bausatz: Groß/Klein"},
        files=[("files", (n, io.BytesIO(c))) for n, c in contents.items()],
    )
    assert "Alles als ZIP" in r.text
    r = anna.get(f"/models/{uuid_of(1)}/zip")
    assert r.headers["content-disposition"] == "attachment; filename*=UTF-8''Bausatz_%20Gro%C3%9F-Klein.zip"
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        assert zf.testzip() is None
        assert {n: zf.read(n) for n in zf.namelist()} == contents
    assert len(r.content) < len(big) + 200_000  # STL ist komprimiert


def test_single_file_and_missing_file(clients, tmp_path):
    _, anna, _ = clients
    mid = create(anna, "Einzeln")
    assert "Alles als ZIP" not in anna.get(f"/models/{mid}").text
    (tmp_path / "files" / str(internal_id(mid)) / "teil.stl").unlink()
    assert anna.get(f"/models/{mid}/zip").status_code == 404


def test_private(clients):
    admin, anna, _ = clients
    mid = create(anna, "Geheim")
    anna.post("/api/models/bulk", json={"ids": [mid], "private": True})
    assert admin.get(f"/models/{mid}/zip").status_code == 404
    assert anna.get(f"/models/{mid}/zip").status_code == 200
