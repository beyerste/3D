"""Filamentlager: Spulen und Verbrauch über das Druckprotokoll."""

import io
import re

import pytest
from sqlalchemy import text

from app import db
from app.colors import color_group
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
    mid = create(anna, "A")
    log(anna, mid, (spool, "33.33"))
    form = {"material": "PLA", "color": "#ff0000", "total_grams": "1000"}
    # Speichern ohne Änderung am (gerundeten) Rest verschiebt nichts
    assert 'value="966.7"' in anna.get(f"/filament/{spool}/bearbeiten").text
    anna.post(f"/filament/{spool}/bearbeiten", data={**form, "remaining_grams": "966.7"})
    anna.post("/drucke/1/loeschen")
    assert remaining(anna, spool) == "1000"
    log(anna, mid, (spool, "100"))
    anna.post(f"/filament/{spool}/bearbeiten", data={**form, "remaining_grams": "500"})
    assert remaining(anna, spool) == "500"
    log(anna, mid, (spool, "100"))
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
    assert ben.post("/filament", data={"material": "PLA"}).status_code == 403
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
    page = anna.get(f"/filament?vorlage={spool}").text
    form = page.split('id="neue-spule"')[1]
    assert 'id="neue-spule"' not in ben.get("/filament").text
    for part in ('value="PLA"', 'value="Prusament"', 'value="Rot"', 'value="#ff0000"', 'value="750"', "215 Grad"):
        assert part in form, part
    assert "12.0" not in form  # der Rest wird nicht übernommen, die neue Spule ist voll
    assert re.search(r'name="sealed" value="1" checked', form)
    assert "Werte übernommen" not in anna.get("/filament?vorlage=99").text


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


def shown(client, query=""):
    """IDs der angezeigten vollen und angebrochenen Spulen."""
    page = client.get("/filament" + query).text.split("Leere Spulen")[0]
    return [int(i) for i in re.findall(r'id="spule-(\d+)"', page)]


def test_filter_by_material_color_and_rest(clients):
    _, anna, _ = clients
    red = add_spool(anna, material="PLA", color="#C12E1F")
    dark_red = add_spool(anna, material="PETG-CF", color="#9D2235", remaining_grams="99")
    blue = add_spool(anna, material="PLA", color="#0A2989", remaining_grams="100")
    assert sorted(shown(anna)) == [red, dark_red, blue]
    assert sorted(shown(anna, "?material=PLA")) == [red, blue]
    assert sorted(shown(anna, "?farbe=Rot")) == [red, dark_red]
    assert shown(anna, "?fast_leer=1") == [dark_red]
    assert shown(anna, "?material=PLA&farbe=Rot") == [red]
    assert shown(anna, "?material=PLA&fast_leer=1") == []
    assert "Keine Spule passt" in anna.get("/filament?material=PLA&fast_leer=1").text
    assert shown(anna, "?farbe=Unsinn") == []

    # Andere Gruppen behalten ihren Filter, die eigene lässt sich umschalten oder abwählen
    page = anna.get("/filament?material=PLA&farbe=Rot").text
    assert "(1 von 3)" in page
    for url in ("/filament?material=PETG-CF&amp;farbe=Rot", "/filament?material=PLA&amp;farbe=Blau", '/filament?farbe=Rot"', '/filament?material=PLA"'):
        assert f'href="{url}' in page, url


def test_order_material_color_rest(clients):
    _, anna, _ = clients
    red, black = {"color": "#C12E1F"}, {"color": "#101010", "color_name": "Schwarz"}
    expected = [
        add_spool(anna, **data)
        for data in (
            {"material": "PETG", **red},
            {"material": "PLA", **black, "manufacturer": "Z", "remaining_grams": "200"},
            {"material": "PLA", **black, "manufacturer": "A", "remaining_grams": "700"},
            {"material": "PLA", **black, "total_grams": "500", "sealed": "1"},  # verpackt: auch mit weniger Rest dahinter
            {"material": "PLA", **black, "sealed": "1"},
            {"material": "PLA", "color_name": "Dunkelrot", "color": "#9D2235"},
            {"material": "PLA", **red, "color_name": "Rot", "remaining_grams": "50"},
        )
    ]
    assert shown(anna) == expected
    # Unabhängig von der Reihenfolge beim Anlegen
    first = add_spool(anna, material="ASA", color="#FFFFFF")
    assert shown(anna) == [first, *expected]


def test_card_lines(clients):
    _, anna, _ = clients
    add_spool(anna, manufacturer="Prusament", color_name="Galaxieblau")
    add_spool(anna, material="PETG", color_name="", color="#00AE42")
    page = anna.get("/filament").text
    assert re.search(r"<strong>PLA</strong>\s*<div>Galaxieblau</div>\s*<div class=\"muted small\">Prusament</div>", page)
    assert re.search(r"<strong>PETG</strong>\s*<div>Grün</div>", page)  # ohne Farbname: Grundton


def test_filter_hides_unmatching_empty_spools(clients):
    _, anna, _ = clients
    add_spool(anna, material="PETG")
    used = add_spool(anna)
    anna.post(f"/filament/{used}/bearbeiten", data={"material": "PLA", "remaining_grams": "0", "empty": "1"})
    assert "Leere Spulen (1)" in anna.get("/filament").text
    assert "Leere Spulen" not in anna.get("/filament?material=PETG").text
    assert "Leere Spulen" not in anna.get("/filament?fast_leer=1").text


@pytest.mark.parametrize("color, group", [
    ("#FFFFFF", "Weiß"), ("#808080", "Grau"), ("#5B6579", "Grau"), ("#000000", "Schwarz"), ("#161616", "Schwarz"),
    ("#FF0000", "Rot"), ("#9D2235", "Rot"), ("#FF6A13", "Orange"), ("#FEC600", "Gelb"), ("#E4BD68", "Gelb"),
    ("#00AE42", "Grün"), ("#00B1B7", "Türkis"), ("#0086D6", "Blau"), ("#0A2342", "Blau"), ("#5E43B7", "Lila"),
    ("#F55A74", "Rot"), ("#EC008C", "Rosa"), ("#F5B6CD", "Rosa"), ("#F7E6DE", "Beige"), ("#D3B7A7", "Beige"),
    ("#9D432C", "Braun"), ("#6F5034", "Braun"),
])
def test_color_group(color, group):
    assert color_group(color) == group


def test_spools_belong_to_producer(clients):
    admin, anna, ben = clients
    annas, admins = add_spool(anna), add_spool(admin, color_name="Kirsch", color="#ff0101")
    given = add_spool(admin, color_name="Mais", color="#ffff00", besitzer="2")
    page = ben.get("/filament").text
    assert "gehört anna" in page and "gehört admin" in page and "/bearbeiten" not in page
    page = ben.get("/filament?producer=2&material=PLA").text
    assert f'id="spule-{annas}"' in page and f'id="spule-{given}"' in page and f'id="spule-{admins}"' not in page
    assert 'href="/filament?material=PLA"' in page
    # Ändern nur eigene, übergeben nur Admins
    assert anna.get(f"/filament/{admins}/bearbeiten").status_code == 403
    form = {"material": "PLA", "color": "#ff0000", "color_name": "Rot"}
    assert anna.post(f"/filament/{annas}/bearbeiten", data={**form, "besitzer": "1"}).status_code == 400
    assert admin.post(f"/filament/{annas}/bearbeiten", data={**form, "besitzer": "3"}).status_code == 400
    # Producer drucken mit ihren eigenen, Benutzer wählen aus allen
    mid = create(ben, "Halter")
    assert log(anna, mid, (admins, "5")).status_code == 400
    assert log(anna, mid, (annas, "5")).status_code == log(ben, mid, (admins, "5")).status_code == 303
    assert "Kirsch" not in anna.get(f"/models/{mid}/gedruckt").text and "Kirsch" in ben.get(f"/models/{mid}/gedruckt").text
    assert admin.post(f"/filament/{annas}/bearbeiten", data={**form, "besitzer": "1"}).status_code == 200
    assert anna.get(f"/filament/{annas}/bearbeiten").status_code == 403
    admin.post("/benutzer/2/rolle", data={"rolle": "benutzer"})
    assert "gehört anna" not in ben.get("/filament").text


def test_old_spools_get_a_producer(clients):
    admin, anna, ben = clients
    loose, loaded = add_spool(anna), add_spool(anna)
    pid = int(admin.post("/drucker", data={"name": "P1S"}, follow_redirects=False).headers["location"].rsplit("-", 1)[1])
    with db.open_session() as session:
        session.execute(text("UPDATE spools SET created_by_id = 3"))  # Ben ist kein Producer
        session.execute(text(f"UPDATE spools SET printer_id = {pid} WHERE id = {loaded}"))
        session.commit()
    db.reset_engine()
    with db.open_session() as session:
        assert (session.get(Spool, loose).created_by_id, session.get(Spool, loaded).created_by_id) == (None, 1)
    # Ohne Besitzer nutzen sie die Admins; beim Einlegen bekommen sie den Besitzer des Druckers
    assert anna.get(f"/filament/{loose}/bearbeiten").status_code == 403
    assert admin.post(f"/drucker/{pid}/spulen", data={"spool_id": loose}).status_code == 200
    with db.open_session() as session:
        assert session.get(Spool, loose).created_by_id == 1
