"""Druckprotokoll: Drucke eintragen, ändern, löschen."""

import io
import re

from tests.helpers import internal_id
from tests.test_rights import clients, create  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20


def add_print(client, mid, photo=None, **data):
    files = {"photo": (photo, io.BytesIO(PNG))} if photo else None
    return client.post(f"/models/{mid}/drucke", data=data, files=files, follow_redirects=False)


def print_id(response):
    return int(re.search(r"#druck-(\d+)$", response.headers["location"]).group(1))


def stored_photos(tmp_path):
    return sorted(p.relative_to(tmp_path / "files").as_posix() for p in (tmp_path / "files").rglob("druck-*"))


def test_add_edit_delete(clients, tmp_path):
    _, anna, _ = clients
    mid = create(anna, "Halter")
    r = add_print(anna, mid, photo="Bild.PNG", printed_on="2026-12-20", result="mangel", filament="petg", note="mit Stützen")
    assert r.status_code == 303
    pid = print_id(r)
    page = anna.get(f"/models/{mid}").text
    for part in ("20.12.2026", "mit Mängeln", "PETG", "mit Stützen", "von anna", "status-gedruckt"):
        assert part in page, part
    assert anna.get(f"/drucke/{pid}/foto").content == PNG
    # Das Foto gehört zum Druck, nicht zu den Dateien des Modells
    assert "druck-2026" not in page.split("<h2>Dateien</h2>")[1]

    # Neues Foto ersetzt das alte, „entfernen“ löscht es
    anna.post(f"/drucke/{pid}/bearbeiten", data={"printed_on": "2026-12-21", "result": "gut"},
              files={"photo": ("neu.jpg", io.BytesIO(b"neu"))})
    assert stored_photos(tmp_path) == [f"{internal_id(mid)}/druck-2026-12-21.jpg"]
    anna.post(f"/drucke/{pid}/bearbeiten", data={"printed_on": "2026-12-21", "result": "gut", "remove_photo": "1"})
    assert stored_photos(tmp_path) == []
    assert anna.get(f"/drucke/{pid}/foto").status_code == 404

    assert anna.post(f"/drucke/{pid}/loeschen", follow_redirects=False).status_code == 303
    assert "Noch kein Druck eingetragen" in anna.get(f"/models/{mid}").text


def test_invalid_input(clients):
    _, anna, _ = clients
    mid = create(anna, "Halter")
    assert add_print(anna, mid, result="super").status_code == 400
    assert add_print(anna, mid, photo="boese.svg").status_code == 400
    assert add_print(anna, 99).status_code == 404
    assert "Noch kein Druck eingetragen" in anna.get(f"/models/{mid}").text


def test_failed_print_keeps_status(clients):
    _, anna, _ = clients
    mid = create(anna, "Halter")
    add_print(anna, mid, result="fehl")
    assert "status-gedruckt" not in anna.get(f"/models/{mid}").text


def test_rights(clients):
    admin, anna, ben = clients
    mid = create(anna, "Annas")
    # Ben darf seinen Druck eintragen, ändert damit aber nicht den Status von Annas Modell
    pid = print_id(add_print(ben, mid, note="Bens Druck"))
    assert "status-gedruckt" not in anna.get(f"/models/{mid}").text
    assert anna.get(f"/drucke/{pid}/bearbeiten").status_code == 403
    assert anna.post(f"/drucke/{pid}/loeschen").status_code == 403
    assert ben.get(f"/drucke/{pid}/bearbeiten").status_code == 200
    assert admin.get(f"/drucke/{pid}/bearbeiten").status_code == 200
    # Benutzer löschen lässt den Eintrag stehen
    admin.post("/benutzer/3/delete")
    page = anna.get(f"/models/{mid}").text
    assert "Bens Druck" in page and "von ben" not in page


def test_private_model_hides_prints(clients):
    admin, anna, _ = clients
    mid = create(anna, "Geheim")
    pid = print_id(add_print(anna, mid, photo="a.png"))
    anna.post("/api/models/bulk", json={"ids": [mid], "private": True})
    assert anna.get(f"/drucke/{pid}/foto").status_code == 200
    for url in (f"/drucke/{pid}/foto", f"/drucke/{pid}/bearbeiten"):
        assert admin.get(url).status_code == 404
    assert add_print(admin, mid).status_code == 404


def test_merge_moves_prints(clients, tmp_path):
    _, anna, _ = clients
    a, b = create(anna, "A"), create(anna, "B")
    pid = print_id(add_print(anna, b, photo="a.png", printed_on="2026-12-20", note="aus B"))
    anna.post("/api/models/merge", json={"ids": [a, b], "target_id": a})
    assert "aus B" in anna.get(f"/models/{a}").text
    assert anna.get(f"/drucke/{pid}/foto").content == PNG
    assert stored_photos(tmp_path) == [f"{internal_id(a)}/druck-2026-12-20.png"]


def test_delete_model_removes_prints(clients, tmp_path):
    _, anna, _ = clients
    mid = create(anna, "Weg")
    pid = print_id(add_print(anna, mid, photo="a.png"))
    anna.post(f"/models/{mid}/delete")
    assert anna.get(f"/drucke/{pid}/foto").status_code == 404
    anna.post(f"/papierkorb/{mid}/loeschen")
    assert anna.get(f"/drucke/{pid}/foto").status_code == 404
    assert stored_photos(tmp_path) == []
