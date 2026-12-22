"""Filamentlager: Spulen und Verbrauch über das Druckprotokoll."""

import io
import re

import pytest
from sqlalchemy import text

from app import db
from app.models import Spool
from tests.test_rights import clients, create  # noqa: F401
from tests.test_slices import PLATE_1, PLATE_2, make


def add_spool(client, **data):
    r = client.post("/filament", data={"material": "pla", "color_name": "Rot", "color": "#ff0000", **data}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("-", 1)[1])


def remaining(client, spool_id):
    card = client.get("/filament").text.split(f'id="spule-{spool_id}"')[1]
    return re.search(r"noch ([\d,]+) g", card).group(1)


def log(client, mid, *usages, **data):
    data = {**data, "usage_spool": [str(s or "") for s, _ in usages], "usage_grams": [str(g) for _, g in usages]}
    return client.post(f"/models/{mid}/drucke", data=data, follow_redirects=False)


def test_usage_reduces_spool(clients):
    _, anna, _ = clients
    red, blue = add_spool(anna), add_spool(anna, color_name="Blau", total_grams="750", remaining_grams="200,5")
    mid = create(anna, "Halter")
    assert log(anna, mid, (red, "12,5"), ("", ""), (blue, "50.5")).status_code == 303
    assert remaining(anna, red) == "988" and remaining(anna, blue) == "150"
    page = anna.get(f"/models/{mid}").text
    assert "PLA Rot 12,5 g" in page and '<span class="filament">PLA</span>' in page

    # Ändern rechnet neu, Löschen gibt den Verbrauch zurück
    anna.post("/drucke/1/bearbeiten", data={"result": "gut", "usage_spool": [str(red)], "usage_grams": ["100"]})
    assert remaining(anna, red) == "900" and remaining(anna, blue) == "200"
    anna.post("/drucke/1/loeschen")
    assert remaining(anna, red) == "1000"


@pytest.mark.parametrize("spool, grams", [(1, "abc"), (1, "-5"), (1, "nan"), (99, "5"), ("x", "5")])
def test_invalid_usage(clients, spool, grams):
    _, anna, _ = clients
    add_spool(anna)
    mid = create(anna, "Halter")
    assert log(anna, mid, (spool, grams)).status_code == 400
    assert "Noch kein Druck eingetragen" in anna.get(f"/models/{mid}").text


def test_correct_remaining_by_hand(clients):
    _, anna, _ = clients
    spool = add_spool(anna)
    log(anna, create(anna, "A"), (spool, "33.33"))
    form = {"material": "PLA", "color": "#ff0000", "total_grams": "1000"}
    # Speichern ohne Änderung am (gerundeten) Rest verschiebt nichts
    assert 'value="966.7"' in anna.get(f"/filament/{spool}/bearbeiten").text
    anna.post(f"/filament/{spool}/bearbeiten", data={**form, "remaining_grams": "966.7"})
    anna.post("/drucke/1/loeschen")
    assert remaining(anna, spool) == "1000"
    log(anna, 1, (spool, "100"))
    anna.post(f"/filament/{spool}/bearbeiten", data={**form, "remaining_grams": "500"})
    assert remaining(anna, spool) == "500"
    log(anna, 1, (spool, "100"))
    assert remaining(anna, spool) == "400"


def test_deleting_model_keeps_consumption(clients):
    _, anna, _ = clients
    spool = add_spool(anna)
    mid = create(anna, "A")
    log(anna, mid, (spool, "100"))
    anna.post(f"/models/{mid}/delete")
    assert remaining(anna, spool) == "900"
    anna.post(f"/papierkorb/{mid}/loeschen")
    assert remaining(anna, spool) == "900"


def test_deleted_spool_stays_in_log(clients):
    _, anna, _ = clients
    spool = add_spool(anna)
    mid = create(anna, "A")
    log(anna, mid, (spool, "100"))
    anna.post(f"/filament/{spool}/loeschen")
    assert "PLA Rot 100 g" in anna.get(f"/models/{mid}").text
    anna.post("/drucke/1/bearbeiten", data={"result": "mangel"})
    assert "PLA Rot 100 g" in anna.get(f"/models/{mid}").text


def test_empty_spool_not_offered(clients):
    _, anna, _ = clients
    spool = add_spool(anna)
    mid = create(anna, "A")
    log(anna, mid, (spool, "950"))
    assert "fast leer" in anna.get("/filament").text
    assert "PLA Rot (noch 50 g)" in anna.get(f"/models/{mid}").text
    anna.post(f"/filament/{spool}/bearbeiten", data={"material": "PLA", "color_name": "Rot", "remaining_grams": "0", "empty": "1"})
    assert "PLA Rot (noch" not in anna.get(f"/models/{mid}").text
    assert "PLA Rot (noch" in anna.get("/drucke/1/bearbeiten").text  # beim alten Druck weiterhin gewählt


def test_rights_and_user_delete(clients):
    admin, anna, ben = clients
    spool = add_spool(anna)
    assert "/bearbeiten" not in ben.get("/filament").text
    assert ben.get(f"/filament/{spool}/bearbeiten").status_code == 403
    assert ben.post(f"/filament/{spool}/loeschen").status_code == 403
    # Verwenden darf Ben sie
    assert log(ben, create(ben, "B"), (spool, "10")).status_code == 303
    assert remaining(anna, spool) == "990"
    assert admin.post("/benutzer/2/delete", follow_redirects=False).status_code == 303
    assert admin.get(f"/filament/{spool}/bearbeiten").status_code == 200


def test_spool_validation(clients):
    _, anna, _ = clients
    assert anna.post("/filament", data={"material": " "}).status_code == 400
    assert anna.post("/filament", data={"material": "PLA", "color": "red;x"}).status_code == 400


def test_slicer_values_prefill_form(clients):
    _, anna, _ = clients
    add_spool(anna)

    def upload(content):
        return anna.post("/models", data={"title": "A"}, files=[("files", ("a.3mf", io.BytesIO(content)))]).text

    page = upload(make(PLATE_1))
    assert 'value="40.0"' in page and "PETG laut Slicer" in page
    assert "laut Slicer</span>\n</div>" not in upload(make(PLATE_1, PLATE_2))  # mehrere Platten: unklar, welche


SEALED = "neu, original verpackt</span>"


def test_sealed_until_first_print(clients):
    _, anna, _ = clients
    spool = add_spool(anna, sealed="1")
    assert SEALED in anna.get("/filament").text
    mid = create(anna, "A")
    assert "original verpackt)" in anna.get(f"/models/{mid}").text
    log(anna, mid, (spool, "10"))
    assert SEALED not in anna.get("/filament").text
    # Von Hand setzen und wieder entfernen; eine leere Spule ist nicht mehr verpackt
    form = {"material": "PLA", "total_grams": "1000"}
    for extra, expected in (({"sealed": "1"}, True), ({}, False), ({"sealed": "1", "empty": "1"}, False)):
        anna.post(f"/filament/{spool}/bearbeiten", data={**form, **extra})
        assert (SEALED in anna.get("/filament").text) is expected


def test_new_spool_from_existing(clients):
    _, anna, ben = clients
    spool = add_spool(anna, manufacturer="Prusament", total_grams="750", remaining_grams="12", note="215 Grad")
    page = ben.get(f"/filament?vorlage={spool}").text  # auch von fremden Spulen
    form = page.split('id="neue-spule"')[1]
    for part in ('value="PLA"', 'value="Prusament"', 'value="Rot"', 'value="#ff0000"', 'value="750"', "215 Grad"):
        assert part in form, part
    assert "12.0" not in form  # der Rest wird nicht übernommen, die neue Spule ist voll
    assert re.search(r'name="sealed" value="1" checked', form)
    assert "Werte übernommen" not in ben.get("/filament?vorlage=99").text


def test_migration_adds_sealed(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.reset_engine()
    with db.open_session() as session:
        session.add(Spool(material="PLA"))
        session.commit()
        session.execute(text("ALTER TABLE spools DROP COLUMN sealed"))
        session.commit()
    db.reset_engine()
    with db.open_session() as session:
        assert session.get(Spool, 1).sealed is False
    db.reset_engine()
