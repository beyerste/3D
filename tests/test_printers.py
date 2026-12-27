"""Drucker anlegen und Vorlagen als Druckaufträge in ihre Warteschlange stellen."""

import re
import sqlite3

from app import db
from app.models import PrintJob
from app.spool_match import Change, Need, pair_changes
from tests.test_deduct import RED, plate, upload
from tests.test_rights import clients, create  # noqa: F401
from tests.test_spools import add_spool, remaining


ADMIN, ANNA, BEN = 1, 2, 3  # Benutzer-IDs aus clients


def add_printer(client, name="P1S", **data):
    r = client.post("/drucker", data={"name": name, **data}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("-", 1)[1])


def order(client, mid, note="", producer="", **filaments):
    """Druckauftrag erteilen; er ist danach neu und noch auf keinem Drucker. Ohne producer: der einzige, den es gibt."""
    data = {"note": note, "producer_id": producer, **filaments}
    r = client.post(f"/models/{mid}/auftraege", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    return max(int(i) for i in re.findall(r"#auftrag-(\d+)", client.get(f"/models/{mid}").text))


def plan(client, job, printer):
    r = client.post(f"/auftraege/{job}/bearbeiten", data={"printer_id": printer}, follow_redirects=False)
    assert r.status_code == 303, r.text


def add_job(client, mid, printer, note="", **filaments):
    job = order(client, mid, note, **filaments)
    plan(client, job, printer)
    return job


def wish(choice, source="PLA|#FF0000", material="", color=""):
    return {
        "filament_von": source, "filament_wahl": str(choice), "filament_material": material, "filament_farbe": color,
    }


def inbox(client):
    """IDs der neuen Aufträge in der angezeigten Reihenfolge."""
    page = client.get("/drucker").text
    if 'id="neue-auftraege"' not in page:
        return []
    return [int(i) for i in re.findall(r'id="auftrag-(\d+)"', page.split('id="neue-auftraege"')[1].split("</section>")[0])]


def queue(client, printer):
    """Auftrags-IDs eines Druckers in der angezeigten Reihenfolge."""
    section = client.get("/drucker").text.split(f'id="drucker-{printer}"')[1].split("</section>")[0]
    return [int(i) for i in re.findall(r'id="auftrag-(\d+)"', section)]


def test_create_edit_delete_printer(clients):
    _, anna, ben = clients
    pid = add_printer(anna, "Keller", type="Bambu Lab P1S", note="0,4 mm")
    page = ben.get("/drucker").text
    assert "Keller" in page and "Bambu Lab P1S" in page and "0,4 mm" in page
    assert f"/drucker/{pid}/bearbeiten" not in page
    assert ben.post(f"/drucker/{pid}/bearbeiten", data={"name": "X"}).status_code == 403
    assert ben.post(f"/drucker/{pid}/loeschen").status_code == 403
    assert ben.post("/drucker", data={"name": "Bens"}).status_code == 403
    assert 'id="neuer-drucker"' not in ben.get("/drucker").text
    assert anna.post("/drucker", data={"name": "  "}).status_code == 400
    anna.post(f"/drucker/{pid}/bearbeiten", data={"name": "Werkstatt"})
    assert "Werkstatt" in anna.get("/drucker").text
    mid = create(anna, "Halter")
    waiting, job = order(anna, mid), add_job(anna, mid, pid)
    anna.post(f"/drucker/{pid}/loeschen")
    assert "Noch kein Drucker angelegt" in anna.get("/drucker").text
    assert inbox(anna) == [waiting, job]  # der Auftrag geht nicht verloren


def test_queue_order_and_change(clients):
    _, anna, _ = clients
    one, two = add_printer(anna, "Eins"), add_printer(anna, "Zwei")
    a, b, c = (add_job(anna, create(anna, t), one, note=f"Notiz {t}") for t in "ABC")
    assert queue(anna, one) == [a, b, c]
    anna.post(f"/auftraege/{c}/verschieben", data={"richtung": "hoch"})
    anna.post(f"/auftraege/{a}/verschieben", data={"richtung": "hoch"})  # steht schon vorn
    assert queue(anna, one) == [a, c, b]
    anna.post(f"/auftraege/{a}/verschieben", data={"richtung": "runter"})
    assert queue(anna, one) == [c, a, b]
    anna.post(f"/auftraege/{c}/bearbeiten", data={"printer_id": two, "note": "eilig"})
    assert (queue(anna, one), queue(anna, two)) == ([a, b], [c])
    assert "eilig" in anna.get("/drucker").text
    anna.post(f"/auftraege/{a}/loeschen")
    assert queue(anna, one) == [b]


def test_printed_finishes_job_and_deducts(clients):
    _, anna, _ = clients
    red, pid = add_spool(anna), add_printer(anna, "Keller")
    mid = upload(anna, [plate(RED)])
    first, second = add_job(anna, mid, pid), add_job(anna, mid, pid)
    # Bei mehreren Aufträgen erledigt der allgemeine Knopf keinen davon
    assert 'type="hidden" name="auftrag"' not in anna.get(f"/models/{mid}").text
    r = anna.post(f"/models/{mid}/gedruckt", data={"auftrag": first})
    assert "auf Keller" in r.text and "status-gedruckt" in r.text
    assert queue(anna, pid) == [second]
    assert remaining(anna, red) == "960"
    # Doppelklick zieht nicht noch einmal ab
    assert anna.post(f"/models/{mid}/gedruckt", data={"auftrag": first}).status_code == 404
    assert remaining(anna, red) == "960"
    assert f'type="hidden" name="auftrag" value="{second}"' in anna.get(f"/models/{mid}").text


def test_question_keeps_job_until_answered(clients):
    _, anna, _ = clients
    green, pid = add_spool(anna, color="#00AE42"), add_printer(anna)
    mid = upload(anna, [plate(RED)])
    job = add_job(anna, mid, pid)
    r = anna.post(f"/models/{mid}/gedruckt", data={"auftrag": job})
    assert "Welche Spulen" in r.text and f'name="auftrag" value="{job}"' in r.text
    assert queue(anna, pid) == [job]
    form = {"auftrag": job, "usage_spool": green, "usage_grams": "40"}
    anna.post(f"/models/{mid}/drucke", data={**form, "result": "fehl"})
    assert queue(anna, pid) == [job]  # Fehldruck: Auftrag bleibt offen
    anna.post(f"/models/{mid}/drucke", data=form)
    assert queue(anna, pid) == []
    assert remaining(anna, green) == "920"


def test_rights_and_private_models(clients):
    admin, anna, ben = clients
    pid = add_printer(anna)
    public, secret = create(anna, "Offen"), create(anna, "Geheim")
    anna.post("/api/models/bulk", json={"ids": [secret], "private": True})
    bens, hidden, annas = order(ben, public), add_job(anna, secret, pid), add_job(anna, public, pid)
    assert ben.post(f"/auftraege/{bens}/bearbeiten", data={"printer_id": pid}).status_code == 403
    assert ben.post(f"/models/{public}/gedruckt", data={"auftrag": bens}).status_code == 403
    ben.post(f"/auftraege/{bens}/bearbeiten", data={"note": "eilig"})
    assert "eilig" in anna.get("/drucker").text
    plan(anna, bens, pid)
    assert ben.post(f"/auftraege/{bens}/bearbeiten", data={"note": "zu spät"}).status_code == 403
    assert ben.post(f"/auftraege/{bens}/loeschen").status_code == 403
    # Jeder sieht nur, was er beauftragt hat oder drucken soll, auch der Admin
    assert queue(anna, pid) == [hidden, annas, bens]
    assert (queue(ben, pid), queue(admin, pid)) == ([bens], [])
    assert "Druckauftrag</a>" not in admin.get(f"/models/{public}").text
    assert ben.post(f"/models/{secret}/auftraege").status_code == 404
    for client in (admin, ben):
        for action in ("loeschen", "verschieben", "bearbeiten"):
            assert client.post(f"/auftraege/{annas}/{action}", data={"richtung": "hoch"}).status_code == 404
        assert client.post(f"/models/{public}/gedruckt", data={"auftrag": annas}).status_code == 404
    assert ben.post(f"/models/{public}/gedruckt", data={"auftrag": ""}).status_code == 200
    assert anna.post(f"/models/{secret}/gedruckt", data={"auftrag": annas}).status_code == 400
    anna.post(f"/auftraege/{hidden}/verschieben", data={"richtung": "runter"})
    assert queue(anna, pid) == [annas, hidden, bens]


def test_bulk_trash_merge_and_user_delete(clients):
    admin, anna, _ = clients
    pid = add_printer(anna)
    a, b = create(anna, "A"), create(anna, "B")
    assert anna.post("/api/auftraege", json={"ids": [b, a, b, "gibt-es-nicht"]}).json() == {"added": 2}
    jobs = inbox(anna)
    for job in jobs:
        plan(anna, job, pid)
    assert queue(anna, pid) == jobs
    assert len(jobs) == 2 and anna.get("/drucker").text.index(">B</a>") < anna.get("/drucker").text.index(">A</a>")
    anna.post(f"/models/{a}/delete")
    assert queue(anna, pid) == jobs[:1]
    anna.post(f"/papierkorb/{a}/wiederherstellen")
    assert queue(anna, pid) == jobs
    anna.post("/api/models/merge", json={"ids": [a, b], "target_id": a})
    assert queue(anna, pid) == jobs
    assert admin.post("/benutzer/2/delete").status_code == 200
    assert queue(admin, pid) == jobs
    admin.post(f"/models/{a}/delete")
    admin.post("/papierkorb/leeren")
    assert queue(admin, pid) == []


def changer(client, printer):
    section = client.get("/drucker").text.split(f'id="drucker-{printer}"')[1].split("</section>")[0]
    return [int(i) for i in re.findall(r'href="/filament#spule-(\d+)"', section)]


def test_changer_spools(clients):
    _, anna, ben = clients
    one, two = add_printer(anna, "Eins"), add_printer(anna, "Zwei")
    red, blue = add_spool(anna, sealed="1"), add_spool(anna, color="#0000FF", color_name="Blau")
    for spool in (red, blue):
        anna.post(f"/drucker/{one}/spulen", data={"spool_id": spool})
    assert changer(anna, one) == [red, blue]
    page = anna.get("/filament").text
    assert "im Filamentwechsler" in page and "original verpackt</span>" not in page
    anna.post(f"/drucker/{two}/spulen", data={"spool_id": blue})
    assert (changer(anna, one), changer(anna, two)) == ([red], [blue])
    assert ben.post(f"/drucker/{one}/spulen", data={"spool_id": blue}).status_code == 403
    assert ben.post(f"/drucker/{one}/spulen/{red}/entfernen").status_code == 403
    anna.post(f"/drucker/{one}/spulen/{red}/entfernen")
    assert changer(anna, one) == []
    # Eine leere Spule liegt nicht mehr im Drucker, beim Löschen des Druckers bleiben seine Spulen im Lager
    anna.post(f"/filament/{blue}/bearbeiten", data={"material": "PLA", "color": "#0000FF", "empty": "1"})
    assert changer(anna, two) == []
    anna.post(f"/drucker/{two}/spulen", data={"spool_id": red})
    anna.post(f"/drucker/{two}/loeschen")
    assert remaining(anna, red) == "1000"


def test_job_uses_spools_in_changer(clients):
    _, anna, _ = clients
    pid = add_printer(anna)
    shelf = add_spool(anna, remaining_grams="500")  # wäre ohne Drucker dran: weniger Rest
    mid = upload(anna, [plate(RED)])
    job = add_job(anna, mid, pid)
    assert "nicht im Filamentwechsler" not in anna.get("/drucker").text  # noch nichts zugeordnet
    blue, similar = add_spool(anna, color="#0000FF"), add_spool(anna, color="#F01010")
    anna.post(f"/drucker/{pid}/spulen", data={"spool_id": blue})
    assert "nicht im Filamentwechsler: PLA Rot" in anna.get("/drucker").text
    anna.post(f"/drucker/{pid}/spulen", data={"spool_id": similar})
    assert "nicht im Filamentwechsler" not in anna.get("/drucker").text
    anna.post(f"/models/{mid}/gedruckt", data={"auftrag": job})
    assert (remaining(anna, shelf), remaining(anna, similar)) == ("500", "960")


def test_printer_in_print_log(clients):
    _, anna, _ = clients
    pid, mid = add_printer(anna, "Keller"), create(anna, "Halter")
    anna.post(f"/models/{mid}/drucke", data={"printer_id": pid})
    assert "auf Keller" in anna.get(f"/models/{mid}").text
    anna.post("/drucke/1/bearbeiten", data={"printer_id": ""})
    assert "auf Keller" not in anna.get(f"/models/{mid}").text
    anna.post("/drucke/1/bearbeiten", data={"printer_id": pid})
    anna.post(f"/drucker/{pid}/loeschen")
    page = anna.get(f"/models/{mid}").text
    assert "auf Keller" not in page and "gelungen" in page


def test_old_database_gets_printer_column(clients, tmp_path):
    _, anna, _ = clients
    mid = create(anna, "Alt")
    anna.post(f"/models/{mid}/gedruckt")
    db.reset_engine()
    with sqlite3.connect(tmp_path / "db.sqlite3") as conn:
        conn.execute("DROP INDEX ix_prints_printer_id")
        conn.execute("DROP INDEX ix_spools_printer_id")
        for table in ("prints", "spools"):  # Tabellen ohne die neue Spalte nachbauen
            sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
            old = re.sub(r"\s*printer_id INTEGER,|,\s*FOREIGN KEY\(printer_id\)[^,]*SET NULL", "", sql)
            assert "printer_id" not in old
            columns = ", ".join(c[1] for c in conn.execute(f"PRAGMA table_info({table})") if c[1] != "printer_id")
            conn.execute(old.replace(f"CREATE TABLE {table}", "CREATE TABLE neu"))
            conn.execute(f"INSERT INTO neu ({columns}) SELECT {columns} FROM {table}")
            conn.execute(f"DROP TABLE {table}")
            conn.execute(f"ALTER TABLE neu RENAME TO {table}")
        conn.executescript("DROP TABLE print_jobs; DROP TABLE printers;")
    assert "gelungen" in anna.get(f"/models/{mid}").text
    pid = add_printer(anna)
    job = add_job(anna, mid, pid)
    assert "auf P1S" in anna.post(f"/models/{mid}/gedruckt", data={"auftrag": job}).text


def test_open_jobs_in_menu(clients):
    _, anna, ben = clients

    def badge(client):
        found = re.search(r'href="/drucker"[^>]*>Drucker(?: <span class="badge">(\d+)</span>)?</a>', client.get("/tags").text)
        return found.group(1)

    one, two = add_printer(anna, "Eins"), add_printer(anna, "Zwei")
    assert badge(anna) is None
    public, secret = create(anna, "Offen"), create(anna, "Geheim")
    anna.post("/api/models/bulk", json={"ids": [secret], "private": True})
    job = add_job(anna, public, one)
    add_job(anna, secret, two)
    assert (badge(anna), badge(ben)) == ("2", None)  # Ben hat nichts beauftragt
    anna.post(f"/models/{public}/gedruckt", data={"auftrag": job})
    assert (badge(anna), badge(ben)) == ("1", None)
    anna.post(f"/models/{secret}/delete")
    assert badge(anna) is None


def test_order_goes_to_producer(clients):
    admin, anna, ben = clients
    keller, werkstatt, mid = add_printer(anna, "Keller"), add_printer(admin, "Werkstatt"), create(ben, "Halter")
    form = ben.get(f"/models/{mid}").text.split('id="auftraege"')[1].split("</section>")[0]
    assert "Producer wählen" in form and ">anna</option>" in form and ">admin</option>" in form and ">ben<" not in form
    assert ben.post(f"/models/{mid}/auftraege").status_code == 400  # zwei zur Auswahl, keiner gewählt
    assert ben.post(f"/models/{mid}/auftraege", data={"producer_id": BEN}).status_code == 400
    job, other = order(ben, mid, "2 Stück", ANNA), order(ben, mid, producer=ADMIN)
    assert (inbox(anna), inbox(admin), inbox(ben)) == ([job], [other], [job, other])
    assert "bei anna, noch nicht eingeplant" in ben.get(f"/models/{mid}").text
    assert "Einplanen" in anna.get("/drucker").text and "Einplanen" not in ben.get("/drucker").text
    assert "davon 1 neu" in anna.get("/tags").text
    # Nur auf eigenen Druckern, auch wenn der Admin fremde bearbeiten darf
    assert anna.post(f"/auftraege/{job}/bearbeiten", data={"printer_id": werkstatt}).status_code == 403
    assert admin.post(f"/auftraege/{other}/bearbeiten", data={"printer_id": keller}).status_code == 403
    assert f'<option value="{werkstatt}">' not in anna.get("/drucker").text
    plan(anna, job, keller)
    assert (inbox(anna), queue(anna, keller), queue(ben, keller), queue(admin, keller)) == ([], [job], [job], [])
    assert "bei anna, eingeplant auf Keller" in ben.get(f"/models/{mid}").text
    assert anna.post(f"/auftraege/{job}/bearbeiten", data={"producer_id": ADMIN}).status_code == 400
    plan(anna, job, "")
    assert anna.post(f"/auftraege/{job}/verschieben", data={"richtung": "hoch"}).status_code == 400
    # Weitergeben, solange nichts eingeplant ist
    anna.post(f"/auftraege/{job}/bearbeiten", data={"producer_id": ADMIN})
    assert (inbox(anna), sorted(inbox(admin))) == ([], [job, other])
    ben.post(f"/auftraege/{other}/bearbeiten", data={"producer_id": ANNA})
    assert (inbox(anna), inbox(admin)) == ([other], [job])
    ben.post(f"/auftraege/{other}/loeschen", data={"zurueck": "modell"})
    assert inbox(ben) == [job]
    assert ben.post("/api/auftraege", json={"ids": [mid], "producer_id": ANNA}).json() == {"added": 1}
    assert len(inbox(anna)) == 1


def test_printer_changes_owner(clients):
    admin, anna, ben = clients
    pid, mid = add_printer(admin, "Keller"), create(ben, "Halter")
    job = order(ben, mid, producer=ADMIN)
    plan(admin, job, pid)
    assert "Gehört" in admin.get(f"/drucker/{pid}/bearbeiten").text
    assert anna.get(f"/drucker/{pid}/bearbeiten").status_code == 403
    assert admin.post(f"/drucker/{pid}/bearbeiten", data={"name": "Keller", "besitzer": BEN}).status_code == 400
    admin.post(f"/drucker/{pid}/bearbeiten", data={"name": "Keller", "besitzer": ANNA})
    assert (queue(anna, pid), queue(admin, pid)) == ([job], [])
    # Ohne Producer-Rolle geht alles an den Admin
    assert anna.post(f"/drucker/{pid}/bearbeiten", data={"name": "Keller", "besitzer": ANNA}).status_code == 200
    admin.post(f"/benutzer/{ANNA}/rolle", data={"rolle": "benutzer"})
    assert (queue(anna, pid), queue(admin, pid)) == ([], [job])


def test_admins_print_without_producer(clients):
    admin, _, ben = clients
    admin.post(f"/benutzer/{ANNA}/rolle", data={"rolle": "benutzer"})
    job = order(ben, create(ben, "Halter"))
    assert inbox(admin) == [job]
    assert "brauchst du einen eigenen Drucker" in admin.get("/drucker").text


def test_private_model_needs_producer(clients):
    _, anna, ben = clients
    bens, annas, public = create(ben, "Bens"), create(anna, "Annas"), create(ben, "Offen")
    ben.post("/api/models/bulk", json={"ids": [bens], "private": True})
    anna.post("/api/models/bulk", json={"ids": [annas], "private": True})
    assert "Druckauftrag erstellen" not in ben.get(f"/models/{bens}").text
    assert ben.post(f"/models/{bens}/auftraege").status_code == 403
    assert ben.post("/api/auftraege", json={"ids": [public, bens]}).status_code == 403
    assert inbox(ben) == []
    assert anna.post(f"/models/{annas}/auftraege", data={"producer_id": ADMIN}).status_code == 400
    job = order(anna, annas)
    assert inbox(anna) == [job] and inbox(ben) == []


def test_models_of_a_producer_only_go_to_him(clients):
    admin, anna, ben = clients
    add_printer(admin, "Werkstatt")
    annas, bens, admins = create(anna, "Annas"), create(ben, "Bens"), create(admin, "Admins")
    form = ben.get(f"/models/{annas}").text.split('id="auftraege"')[1].split("</section>")[0]
    assert ">anna</option>" in form and ">admin</option>" not in form and "nur dort beauftragt" in form
    for mid in (bens, admins):
        assert "nur dort beauftragt" not in ben.get(f"/models/{mid}").text
        order(ben, mid, producer=ADMIN)
    r = ben.post(f"/models/{annas}/auftraege", data={"producer_id": ADMIN})
    assert r.status_code == 400 and "anna hochgeladen" in r.text
    job = order(ben, annas)  # ohne Angabe geht er an anna
    assert inbox(anna) == [job]
    assert anna.post(f"/auftraege/{job}/bearbeiten", data={"producer_id": ADMIN}).status_code == 400
    # Mehrere auf einmal: ganz oder gar nicht
    before = inbox(ben)
    assert ben.post("/api/auftraege", json={"ids": [bens, annas], "producer_id": ADMIN}).status_code == 400
    assert inbox(ben) == before
    assert ben.post("/api/auftraege", json={"ids": [bens, annas], "producer_id": ANNA}).json() == {"added": 2}
    # Ohne Producer-Rolle ist die Vorlage wieder frei
    admin.post(f"/benutzer/{ANNA}/rolle", data={"rolle": "benutzer"})
    order(ben, annas, producer=ADMIN)


def test_older_order_keeps_its_producer(clients):
    """Aufträge aus der Zeit vor der Regel bleiben beim Ändern, wo sie sind."""
    admin, anna, ben = clients
    add_printer(admin, "Werkstatt")
    mid = create(ben, "Halter")
    job = order(ben, mid, producer=ADMIN)
    with db.open_session() as session:
        session.get(PrintJob, job).model.created_by_id = ANNA
        session.commit()
    assert f'<option value="{ADMIN}" selected>' in ben.get("/drucker").text
    ben.post(f"/auftraege/{job}/bearbeiten", data={"producer_id": ADMIN, "note": "eilig"})
    assert inbox(admin) == [job] and "eilig" in admin.get("/drucker").text
    ben.post(f"/auftraege/{job}/bearbeiten", data={"producer_id": ANNA})
    assert inbox(anna) == [job] and inbox(admin) == []


def test_other_filament_from_stock(clients):
    _, anna, ben = clients
    red, blue = add_spool(anna), add_spool(anna, material="PETG", color="#0000FF", color_name="Nachtblau")
    pid, mid = add_printer(anna), upload(ben, [plate(RED)])
    assert "PETG Nachtblau (noch 1000 g)" in ben.get(f"/models/{mid}").text
    job = order(ben, mid, **wish(blue))
    assert "PETG Nachtblau</strong>" in ben.get(f"/models/{mid}").text and "PETG Nachtblau</strong> 40 g statt PLA Rot" in anna.get("/drucker").text
    plan(anna, job, pid)
    anna.post(f"/drucker/{pid}/spulen", data={"spool_id": red})
    assert "nicht im Filamentwechsler: PETG Blau" in anna.get("/drucker").text
    page = anna.post(f"/models/{mid}/gedruckt", data={"auftrag": job}).text
    assert (remaining(anna, red), remaining(anna, blue)) == ("1000", "960")
    assert '<span class="filament">PETG</span>' in page.split('id="drucke"')[1]


def test_other_filament_free_choice(clients):
    _, anna, ben = clients
    mid = upload(ben, [plate(RED, ("PETG", "#0000FF", 5))])
    two = {
        "filament_von": ["PLA|#FF0000", "PETG|#0000FF"], "filament_wahl": ["anders", "vorlage"],
        "filament_material": ["asa", "PETG"], "filament_farbe": ["Schwarz", ""],
    }
    job = order(ben, mid, **two)
    page = anna.get("/drucker").text
    assert "ASA Schwarz</strong>" in page and "ASA Schwarz</strong> 40 g statt PLA Rot" in page and "PETG Blau 5 g" in page
    # Beim Ändern bleibt der Wunsch stehen, wenn er nicht angefasst wird
    ben.post(f"/auftraege/{job}/bearbeiten", data={"note": "eilig", **two, "filament_wahl": ["bisher", "vorlage"]})
    page = anna.get("/drucker").text
    assert "ASA Schwarz</strong>" in page and "eilig" in page
    ben.post(f"/auftraege/{job}/bearbeiten", data={**two, "filament_wahl": ["vorlage", "vorlage"]})
    page = anna.get("/drucker").text
    assert "ASA Schwarz" not in page and "PLA Rot 40 g" in page and "eilig" in page
    for bad in (wish("anders", color="Kariert"), wish(99), wish("x"), wish("anders", source="PLA|<b>"), {"filament_wahl": "anders"}):
        assert ben.post(f"/models/{mid}/auftraege", data=bad).status_code == 400, bad


def test_changes_survive_new_slicing():
    """Vorlage beim Auftrag noch ohne Filamentangaben, danach gesliced."""
    late = Change("", "", "PETG", "#0000FF")
    red, blue = Need("PLA", "#FF0000", 40), Need("PLA", "#0000FF", 5)
    assert pair_changes([red], [late]) == [(red, late)]
    assert pair_changes([red, blue], [late]) == [(red, None), (blue, None), (None, late)]
    unknown = Need("PLA", "", None)
    assert pair_changes([Need("PLA", "", 3), unknown], [Change("PLA", "", "ASA", "")])[0][1].type == "ASA"


def test_old_jobs_stay_on_their_printer(clients, tmp_path):
    _, anna, _ = clients
    pid, mid = add_printer(anna), create(anna, "Alt")
    job = add_job(anna, mid, pid, "alte Notiz")
    db.reset_engine()
    with sqlite3.connect(tmp_path / "db.sqlite3") as conn:
        conn.executescript("""
            CREATE TABLE neu (id INTEGER NOT NULL, printer_id INTEGER NOT NULL, model_id INTEGER NOT NULL, user_id INTEGER,
                position INTEGER NOT NULL, note TEXT NOT NULL, created_at DATETIME NOT NULL, PRIMARY KEY (id),
                FOREIGN KEY(printer_id) REFERENCES printers (id) ON DELETE CASCADE,
                FOREIGN KEY(model_id) REFERENCES models (id) ON DELETE CASCADE, FOREIGN KEY(user_id) REFERENCES users (id));
            INSERT INTO neu SELECT id, printer_id, model_id, user_id, position, note, created_at FROM print_jobs;
            DROP TABLE print_jobs;
            ALTER TABLE neu RENAME TO print_jobs;
            CREATE INDEX ix_print_jobs_printer_id ON print_jobs (printer_id);
            CREATE INDEX ix_print_jobs_model_id ON print_jobs (model_id);
            CREATE INDEX ix_print_jobs_user_id ON print_jobs (user_id);
            ALTER TABLE users DROP COLUMN is_producer;
        """)
    # Anna hatte einen Drucker und ist deshalb jetzt Producer; ihr Auftrag bleibt bei ihr
    assert queue(anna, pid) == [job] and "alte Notiz" in anna.get("/drucker").text
    assert "Producer" in anna.get("/konto").text and "Producer" not in clients[2].get("/konto").text
    assert inbox(anna) == [] and inbox(anna) != [order(anna, mid)]
    with sqlite3.connect(tmp_path / "db.sqlite3") as conn:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'print_jobs_alt'").fetchone()
        assert len(conn.execute("PRAGMA index_list(print_jobs)").fetchall()) == 4


def test_only_spools_of_the_producer(clients):
    admin, anna, ben = clients
    annas, admins = add_spool(anna), add_spool(admin, remaining_grams="500")
    keller, werkstatt, mid = add_printer(anna, "Keller"), add_printer(admin, "Werkstatt"), upload(ben, [plate(RED)])
    page = ben.get(f"/models/{mid}").text
    assert "Aus dem Lager von anna" in page and "Aus dem Lager von admin" in page
    blue = add_spool(admin, color="#0000FF", color_name="Blau")
    bad = {"producer_id": ANNA, **wish(blue)}
    assert ben.post(f"/models/{mid}/auftraege", data=bad).status_code == 400
    # In den Filamentwechsler nur Spulen des Besitzers, auch wenn der Admin einlegt
    assert admin.post(f"/drucker/{keller}/spulen", data={"spool_id": admins}).status_code == 400
    assert admin.post(f"/drucker/{keller}/spulen", data={"spool_id": annas}).status_code == 200
    # Abgezogen wird bei dem, der druckt, obwohl die Spule des Admins weniger Rest hat
    job = order(ben, mid, producer=ANNA)
    plan(anna, job, keller)
    anna.post(f"/models/{mid}/gedruckt", data={"auftrag": job})
    assert (remaining(anna, annas), remaining(anna, admins)) == ("960", "500")
    # Bei Benutzern ist offen, wessen Spule es war
    r = ben.post(f"/models/{mid}/gedruckt", follow_redirects=False)
    assert "/gedruckt?" in r.headers["location"]
    # Wechselt der Drucker den Besitzer, gehen die eingelegten Spulen mit
    admin.post(f"/drucker/{keller}/bearbeiten", data={"name": "Keller", "besitzer": ADMIN})
    assert changer(admin, keller) == [annas] and anna.get(f"/filament/{annas}/bearbeiten").status_code == 403
