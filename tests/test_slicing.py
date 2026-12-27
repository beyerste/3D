"""Filamentmenge: Profile, Hintergrundarbeit und Anzeige, mit einem nachgebauten OrcaSlicer."""

import io
import json
import re
import stat
import struct
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

from app import db, estimates, slicing
from app.main import app

# Verhält sich wie die OrcaSlicer-Kommandozeile: schreibt ergebnis.3mf mit slice_info.config
FAKE_ORCA = """#!/usr/bin/env python3
import json, os, signal, sys, zipfile
args = sys.argv[1:]
model = args[-1]
content = open(model, "rb").read()
assert args.index("--no-check") < args.index("--slice")  # sonst ohne Wirkung
if b"KAPUTT" in content:
    sys.exit(205)
if b"SPEICHER" in content:
    os.kill(os.getpid(), signal.SIGKILL)
if model.endswith(".3mf"):
    assert "Metadata/project_settings.config" not in zipfile.ZipFile(model).namelist()
process = json.load(open(args[args.index("--load-settings") + 1].split(";")[1]))
grams = 20 if process["sparse_infill_density"] == "15%" else 30
out = os.path.join(args[args.index("--outputdir") + 1], args[args.index("--export-3mf") + 1])
with zipfile.ZipFile(out, "w") as zf:
    zf.writestr("Metadata/slice_info.config", "".join(
        f'<plate><metadata key="index" value="{i}"/><metadata key="weight" value="{grams / 2}"/></plate>' for i in (1, 2)))
if "--export-statistics" in args and b"OHNE STATISTIK" not in content:
    count = len(args[args.index("--load-filaments") + 1].split(";"))
    used = [{"id": i + 1, "length": 1000, "weight": grams / 2 / count, "support": {"weight": 0.5}} for i in range(count)]
    parts = [{"name": "Rad <b>", "weight": 3}, {"name": "Rad <b>", "weight": 3}, {"name": "Achse", "weight": 1}]
    for i in (1, 2):
        with open(os.path.join(os.path.dirname(out), f"plate_{i}.statistics.json"), "w") as f:
            json.dump({"summary": {"filaments": used}, "objects": parts if i == 1 else []}, f)
"""


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    orca = tmp_path / "orca-slicer"
    orca.write_text(FAKE_ORCA)
    orca.chmod(orca.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("ORCA_SLICER", str(orca))
    # Die Tests rechnen selbst mit process_next(), nicht im Hintergrund
    monkeypatch.setattr(estimates, "start", lambda: None)
    db.reset_engine()
    with TestClient(app) as c:
        yield c
    db.reset_engine()


def make_3mf(settings=None, slice_info="") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        if settings is not None:
            zf.writestr("Metadata/project_settings.config", json.dumps(settings))
        if slice_info:
            zf.writestr("Metadata/slice_info.config", slice_info)
    return buf.getvalue()


def upload(client, *files) -> str:
    r = client.post("/models", files=[("files", f) for f in files], data={"title": "Teil"}, follow_redirects=False)
    assert r.status_code == 303
    return r.headers["location"]


def run_all():
    while estimates.process_next():
        pass


def test_stl_is_estimated_in_background(client):
    url = upload(client, ("teil.stl", b"solid x"))
    assert "Wird berechnet" in client.get(url).text
    run_all()
    page = client.get(url).text
    assert "ca. 20 g" in page and "STL mit 15 % Füllung" in page
    assert "Wird berechnet" not in page
    assert not list((slicing.data_dir() / "tmp").iterdir())  # aufgeräumt


def test_3mf_uses_its_own_settings(client):
    url = upload(client, ("teil.3mf", make_3mf({"sparse_infill_density": "25%", "filament_type": ["PLA"]})))
    run_all()
    page = client.get(url).text
    assert "ca. 30 g" in page and "STL mit" not in page


def test_already_sliced_3mf_keeps_slicer_value(client):
    info = '<plate><metadata key="index" value="1"/><metadata key="weight" value="12.5"/></plate>'
    url = upload(client, ("teil.3mf", make_3mf({}, info)))
    run_all()
    page = client.get(url).text
    assert "laut Slicer" in page and "Filamentmenge:" not in page


def test_same_part_counts_once_and_parts_add_up(client):
    url = upload(client, ("a.stl", b"solid a"), ("a.3mf", make_3mf({})), ("b.stl", b"solid b"))
    run_all()
    page = client.get(url).text
    assert "ca. 40 g" in page and "alle Teile zusammen" in page


def test_failure_is_shown_and_can_be_retried(client):
    url = upload(client, ("teil.stl", b"KAPUTT"))
    run_all()
    page = client.get(url).text
    assert "Nicht berechenbar" in page and "Jetzt slicen" in page
    assert client.post(url + "/slicen", follow_redirects=False).status_code == 303
    assert "Wird berechnet" in client.get(url).text


def test_out_of_memory_is_named(client):
    url = upload(client, ("teil.stl", b"SPEICHER"))
    run_all()
    assert "zu wenig Arbeitsspeicher" in client.get(url).text


def test_manual_value_wins_and_can_be_cleared(client):
    url = upload(client, ("teil.stl", b"solid x"))
    run_all()
    assert client.post(url + "/edit", data={"title": "Teil", "grams": "88,5"}, follow_redirects=False).status_code == 303
    page = client.get(url).text
    assert "88,5 g" in page and "von Hand eingetragen" in page
    client.post(url + "/edit", data={"title": "Teil", "grams": ""})
    assert "von Hand eingetragen" not in client.get(url).text
    r = client.post(url + "/edit", data={"title": "Teil", "grams": "viel"})
    assert r.status_code == 400 and "Zahl in Gramm" in r.text


def test_nothing_shown_without_orca(client, monkeypatch):
    monkeypatch.setenv("ORCA_SLICER", "/gibt/es/nicht")
    url = upload(client, ("teil.stl", b"solid x"))
    assert "Filamentmenge:" not in client.get(url).text


def test_profiles_take_only_safe_known_values():
    machine, process, filaments = slicing.build_profiles({
        "wall_loops": "4", "support_type": "tree(auto)", "sparse_infill_density": ["25%"], "post_process": ["rm -rf /"], "brim_type": "x;y\n",
        "nozzle_diameter": ["0.6"], "filament_type": ["PLA", "PETG"],
        "filament_density": ["1.24", "1.24", "1.27", "1.27"],  # zwei Düsen: je Filament zwei Werte
    })
    assert process["wall_loops"] == "4" and process["sparse_infill_density"] == "25%"
    assert process["support_type"] == "tree(auto)"
    assert "post_process" not in process and "brim_type" not in process
    assert machine["nozzle_diameter"] == ["0.6"]
    assert [f["filament_density"] for f in filaments] == [["1.24"], ["1.27"]]


def test_profiles_for_stl_use_filament_of_model():
    _, process, filaments = slicing.build_profiles({}, "PETG-CF")
    assert process["sparse_infill_density"] == "15%"
    assert filaments[0]["filament_type"] == ["PETG-CF"] and filaments[0]["filament_density"] == ["1.27"]


def test_old_database_gets_new_columns(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.reset_engine()
    db.get_engine()
    db.reset_engine()
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite3'}")
    with engine.begin() as conn:
        for table, column in (("models", "grams_manual"), ("files", "grams"), ("files", "grams_state")):
            conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
    engine.dispose()
    columns = {c["name"] for c in inspect(db.get_engine()).get_columns("files")}
    assert {"grams", "grams_state"} <= columns
    db.reset_engine()


TWO_COLORS = {"filament_type": ["PLA", "PETG"], "filament_colour": ["#FF0000", "#00FF00FF"]}


def test_details_per_filament_part_and_support(client):
    url = upload(client, ("teil.3mf", make_3mf(TWO_COLORS)))
    run_all()
    page = client.get(url).text
    assert "PLA: 10 g" in page and "PETG: 10 g" in page and "(2,0 m)" in page
    assert "background: #FF0000" in page and "background: #00FF00" in page
    assert "Davon Stützmaterial: 2 g" in page
    assert "Menge je Einzelteil (3)" in page and "2 × Rad &lt;b&gt;: 6 g" in page


def shown_amounts(page: str) -> str:
    """Seite ohne die Formulare (Druck eintragen, Druckauftrag), die die Menge zum Ausfüllen brauchen."""
    return re.sub(r"<form\b.*?</form>", "", page, flags=re.S)


def test_single_file_and_filament_names_amount_once(client):
    url = upload(client, ("teil.stl", b"solid x"))
    run_all()
    page = shown_amounts(client.get(url).text)
    assert page.count("20 g") == 1 and "<th>Filament</th>" not in page
    assert "Druckzeit und Filament" not in page  # die Zahl offener Dateien im Menü darf hier nicht hineinspielen
    client.post(url + "/edit", data={"title": "Teil", "grams": "88,5"})
    page = shown_amounts(client.get(url).text)
    assert page.count("88,5 g") == 1 and page.count("20 g") == 1  # berechneter Wert steht bei der Datei


def test_several_files_keep_amount_per_file(client):
    url = upload(client, ("a.stl", b"solid a"), ("b.stl", b"solid b"))
    run_all()
    page = shown_amounts(client.get(url).text)
    assert page.count("40 g") == 1 and page.count("<td>ca. 20 g</td>") == 2


def test_sliced_file_names_amount_once(client):
    info = (
        '<plate><metadata key="index" value="1"/><metadata key="prediction" value="1800"/><metadata key="weight" value="100"/>'
        '<filament id="1" type="PLA" color="#FF0000" used_g="100"/></plate>'
    )
    url = upload(client, ("a.3mf", make_3mf({}, info)), ("b.3mf", make_3mf({}, info)))
    run_all()
    page = shown_amounts(client.get(url).text)
    assert page.count("100 g") == 2 and page.count("30 Min.") == 2  # je Datei einmal


def test_estimate_survives_missing_statistics(client):
    url = upload(client, ("teil.stl", b"OHNE STATISTIK"))
    run_all()
    assert "ca. 20 g" in client.get(url).text


def add_spool(client, **data):
    data = {"material": "PLA", **data}
    return client.post("/filament", data=data, follow_redirects=False)


def test_material_costs_use_average_price_of_same_material(client):
    url = upload(client, ("teil.3mf", make_3mf(TWO_COLORS)))
    run_all()
    assert "Materialkosten" not in client.get(url).text
    add_spool(client, price_per_kg="20")
    add_spool(client, price_per_kg="30")
    add_spool(client)  # ohne Preis zählt nicht mit
    page = client.get(url).text
    assert "ca. 0,25 €" in page and "PLA 25,00 €/kg" in page and "ohne PETG" in page
    add_spool(client, material="PETG", price_per_kg="50")
    page = client.get(url).text
    assert "ca. 0,75 €" in page and "ohne PETG" not in page
    client.post(url + "/edit", data={"title": "Teil", "grams": "200"})
    assert "ca. 7,50 €" in client.get(url).text  # Anteile bleiben, Menge von Hand


def test_costs_for_already_sliced_file(client):
    info = (
        '<plate><metadata key="index" value="1"/><metadata key="weight" value="100"/>'
        '<filament id="1" type="PLA" color="#FF0000" used_g="100"/></plate>'
    )
    url = upload(client, ("teil.3mf", make_3mf({}, info)))
    run_all()
    add_spool(client, price_per_kg="20")
    page = client.get(url).text
    assert "ca. 2,00 €" in page and "Filamentmenge:" not in page


def test_spool_price_is_shown_checked_and_clearable(client):
    add_spool(client, price_per_kg="24,99")
    assert "24,99 € pro kg" in client.get("/filament").text
    assert 'value="24.99"' in client.get("/filament/1/bearbeiten").text
    client.post("/filament/1/bearbeiten", data={"material": "PLA", "price_per_kg": ""})
    assert "pro kg" not in client.get("/filament").text
    assert add_spool(client, price_per_kg="teuer").status_code == 400


def test_existing_estimates_are_recalculated_after_update(client, tmp_path):
    url = upload(client, ("teil.stl", b"solid x"))
    run_all()
    with db.get_engine().begin() as conn:
        conn.execute(text("ALTER TABLE files DROP COLUMN grams_details"))
    db.reset_engine()
    page = client.get(url).text
    assert "ca. 20 g" in page and "Wird berechnet" in page  # alte Menge bleibt solange stehen
    run_all()
    assert "Wird berechnet" not in client.get(url).text and "(2,0 m)" in client.get(url).text


def test_manual_start_goes_first_and_keeps_old_value(client):
    first = upload(client, ("a.stl", b"solid a"))
    run_all()
    second = upload(client, ("b.stl", b"solid b"))  # wäre als neueste Datei an der Reihe
    r = client.post(first + "/slicen", follow_redirects=False)
    page = client.get(r.headers["location"]).text
    assert "ca. 20 g" in page and "Wird berechnet" in page and "setInterval" in page
    assert client.get(f"/api{first}/slicen").json() == {"pending": 1}
    estimates.process_next()
    assert client.get(f"/api{first}/slicen").json() == {"pending": 0}
    assert client.get(f"/api{second}/slicen").json() == {"pending": 1}
    run_all()
    assert client.get(f"/api{second}/slicen").json() == {"pending": 0}


def test_manual_start_needs_orca(client, monkeypatch):
    url = upload(client, ("teil.stl", b"solid x"))
    monkeypatch.setenv("ORCA_SLICER", "/gibt/es/nicht")
    assert client.post(url + "/slicen", follow_redirects=False).status_code == 409


def test_restart_all_and_failed_only(client):
    ok = upload(client, ("gut.stl", b"solid x"))
    upload(client, ("schlecht.stl", b"KAPUTT"))
    upload(client, ("egal.obj", b"o x"))
    assert client.get("/api/slicen").json()["pending"] == 2  # OBJ zählt nicht
    run_all()
    page = client.get("/slicen").text
    assert "2 von 2 Dateien fertig, 1 nicht berechenbar" in page and "schlecht.stl" in page
    client.post("/slicen", data={"nur_fehler": "1"})
    assert client.get("/api/slicen").json()["pending"] == 1
    run_all()
    page = client.post("/slicen").text
    assert "Alle Dateien werden neu gesliced" in page and "0 von 2 Dateien fertig, 2 offen" in page
    assert "ca. 20 g" in client.get(ok).text  # alte Menge bleibt stehen


def test_restart_all_is_for_admins_and_hides_private_titles(client):
    def login(name, password):
        c = TestClient(app)
        c.post("/login", data={"username": name, "password": password})
        return c

    client.post("/benutzer", data={"username": "chef", "password": "geheim1"})
    admin = login("chef", "geheim1")
    admin.post("/benutzer", data={"username": "anna", "password": "geheim1"})
    anna = login("anna", "geheim1")
    anna.post("/models", files=[("files", ("geheimteil.stl", b"KAPUTT"))], data={"title": "Geheim", "private": "1"})
    run_all()
    page = admin.get("/slicen").text
    assert "1 nicht berechenbar" in page and "geheimteil" not in page and "Geheim" not in page
    assert "/slicen" in admin.get("/").text and 'href="/slicen"' not in anna.get("/").text
    assert anna.get("/slicen").status_code == 403
    assert anna.post("/slicen").status_code == 403
    assert anna.get("/api/slicen").status_code == 403


def broken_zip(name="3D/Objects/teil.model") -> bytes:
    """3MF mit lesbarem Verzeichnis, aber zerstörtem Inhalt (z. B. abgebrochener Download)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(name, "<model>" + "abc" * 500 + "</model>")
    data = bytearray(buf.getvalue())
    start = 30 + len(name)
    data[start:start + 10] = b"\xff" * 10
    return bytes(data)


def test_broken_file_does_not_block_the_queue(client):
    other = upload(client, ("gut.stl", b"solid x"))
    upload(client, ("defekt.3mf", broken_zip()))  # neueste Datei, kommt zuerst dran
    run_all()
    assert "ca. 20 g" in client.get(other).text
    page = client.get("/slicen").text
    assert "defekt.3mf" in page and "beschädigt" in page and "Gerade in Arbeit" not in page


def test_running_file_is_shown_and_reset(client, monkeypatch):
    upload(client, ("teil.stl", b"solid x"))
    seen = []

    def slow(*_):
        seen.append(client.get("/api/slicen").json()["running"])
        raise slicing.SlicingError("Test")

    monkeypatch.setattr(slicing, "estimate", slow)
    run_all()
    assert seen == ["Gerade in Arbeit: teil.stl, seit 0 Sek."]
    assert client.get("/api/slicen").json()["running"] == ""


def test_timeout_moves_on_to_next_file(client, monkeypatch, tmp_path):
    slow = tmp_path / "orca-langsam"
    slow.write_text("#!/bin/sh\nexec sleep 30\n")
    slow.chmod(0o755)
    monkeypatch.setenv("ORCA_SLICER", str(slow))
    monkeypatch.setattr(slicing, "TIMEOUT_SECONDS", 1)
    upload(client, ("a.stl", b"solid a"))
    upload(client, ("b.stl", b"solid b"))
    run_all()
    counts = client.get("/api/slicen").json()
    assert counts["pending"] == 0 and counts["failed"] == 2


def test_unexpected_error_does_not_block_the_queue(client, monkeypatch):
    upload(client, ("teil.stl", b"solid x"))
    monkeypatch.setattr(slicing, "estimate", lambda *_: 1 / 0)
    run_all()
    assert "Datei nicht lesbar" in client.get("/slicen").text


def test_upload_of_broken_3mf_works(client):
    url = upload(client, ("defekt.3mf", broken_zip("3D/3dmodel.model")))
    assert client.get(url).status_code == 200


def test_3mf_without_filament_type(client):
    settings = {"nozzle_temperature": ["220", "230"], "filament_density": ["1.3"], "sparse_infill_density": "15%"}
    url = upload(client, ("teil.3mf", make_3mf(settings)))
    run_all()
    assert "ca. 20 g" in client.get(url).text


def test_service_stop_leaves_file_pending(client, monkeypatch, tmp_path):
    orca = tmp_path / "orca-beendet"
    orca.write_text("#!/bin/sh\nkill -TERM $$\n")
    orca.chmod(0o755)
    monkeypatch.setenv("ORCA_SLICER", str(orca))
    upload(client, ("teil.stl", b"solid x"))
    with pytest.raises(slicing.Stopped):
        estimates.process_next()
    assert client.get("/api/slicen").json()["pending"] == 1


def test_error_text_from_orca_is_shown(client, monkeypatch, tmp_path):
    orca = tmp_path / "orca-fehler"
    orca.write_text("#!/bin/sh\necho '{\"error_string\": \"Objekt zu <gross>\"}' > result.json\nexit 205\n")
    orca.chmod(0o755)
    monkeypatch.setenv("ORCA_SLICER", str(orca))
    upload(client, ("teil.stl", b"solid x"))
    run_all()
    assert "Fehler 205: Objekt zu &lt;gross&gt;" in client.get("/slicen").text


def test_badge_in_menu(client, monkeypatch):
    def badge():
        kind, title, hidden, count = re.search(
            r'id="slice-badge" class="badge badge-(\w+)" title="([^"]*)"( hidden)?>(\d+)<', client.get("/tags").text
        ).groups()
        return None if hidden else (kind, int(count), title)

    assert badge() is None
    upload(client, ("gut.stl", b"solid x"))
    assert badge() == ("waiting", 1, "1 in der Warteschlange")
    run_all()
    assert badge() is None
    upload(client, ("schlecht.stl", b"KAPUTT"))
    run_all()
    assert badge() == ("error", 1, "1 nicht berechenbar")
    # Fehler gehen vor, die Warteschlange steht dann im Hinweistext
    upload(client, ("a.stl", b"solid a"), ("b.stl", b"solid b"))
    assert badge() == ("error", 1, "1 nicht berechenbar, 2 in der Warteschlange")
    monkeypatch.setenv("ORCA_SLICER", "/gibt/es/nicht")
    assert badge() == ("error", 1, "1 nicht berechenbar")


@pytest.mark.parametrize("layers,style,expected", [
    (True, "default", "tree_hybrid"), (True, "tree_slim", "tree_slim"), (False, "default", "default"),
])
def test_variable_layer_height_avoids_organic_supports(client, monkeypatch, tmp_path, layers, style, expected):
    path = tmp_path / "teil.3mf"
    path.write_bytes(make_3mf({"support_type": "tree(auto)", "support_style": style}))
    if layers:
        with zipfile.ZipFile(path, "a") as zf:
            zf.writestr("Metadata/layer_heights_profile.txt", "object_id=1|0;0.2")
    used = []
    run = slicing._run
    monkeypatch.setattr(slicing, "_run", lambda args, work, stop, deadline: (
        used.append(json.loads((work / "prozess.json").read_text())["support_style"]), run(args, work, stop, deadline))[1])
    slicing.estimate(path)
    assert used == [expected]


def test_locked_plates_are_unlocked_in_copy(tmp_path):
    source, target = tmp_path / "a.3mf", tmp_path / "b.3mf"
    with zipfile.ZipFile(source, "w") as zf:
        zf.writestr("Metadata/model_settings.config", '<plate><metadata key="locked" value="true"/></plate>')
    slicing._copy_without_settings(source, target)
    copied = zipfile.ZipFile(target).read("Metadata/model_settings.config").decode()
    assert copied == '<plate><metadata key="locked" value="false"/></plate>'


@pytest.mark.parametrize("name,content,expected", [
    ("teil.3mf", None, [(False, "0", "0"), (True, "0", "0"), (True, "1", "0"), (True, "1", "2")]),
    ("teil.stl", b"solid x", [(True, "0", "0"), (True, "1", "0"), (True, "1", "2")]),
])
def test_empty_first_layer_is_retried_on_bed_and_with_supports(client, monkeypatch, tmp_path, name, content, expected):
    path = tmp_path / name
    path.write_bytes(content or make_3mf({}))
    tried = []
    run = slicing._run

    def fake_run(args, work, stop, deadline):
        process = json.loads((work / "prozess.json").read_text())
        tried.append(("--ensure-on-bed" in args, process["enable_support"], process.get("raft_layers", "0")))
        if len(tried) < len(expected):
            (work / "result.json").write_text(json.dumps({"error_string": "Ball: One object has an empty first layer"}))
            return 156
        return run(args, work, stop, deadline)

    monkeypatch.setattr(slicing, "_run", fake_run)
    assert slicing.estimate(path).grams == 20
    assert tried == expected


def test_other_errors_are_not_retried(client, monkeypatch, tmp_path):
    path = tmp_path / "teil.3mf"
    path.write_bytes(make_3mf({}))
    tried = []
    monkeypatch.setattr(slicing, "_run", lambda args, work, stop, deadline: tried.append(1) or 205)
    with pytest.raises(slicing.SlicingError):
        slicing.estimate(path)
    assert len(tried) == 1


def test_forced_supports_override_settings_of_parts(client, monkeypatch, tmp_path):
    path = tmp_path / "teil.3mf"
    path.write_bytes(make_3mf({"support_type": "tree(manual)"}))
    part = '<metadata key="enable_support" value="0"/><metadata key="wall_loops" value="4"/>'
    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr("Metadata/model_settings.config", part)
    seen = []

    def fake_run(args, work, stop, deadline):
        process = json.loads((work / "prozess.json").read_text())
        config = zipfile.ZipFile(args[-1]).read("Metadata/model_settings.config").decode()
        seen.append((process["support_type"], config))
        (work / "result.json").write_text(json.dumps({"error_string": "One object has an empty first layer"}))
        return 156

    monkeypatch.setattr(slicing, "_run", fake_run)
    with pytest.raises(slicing.SlicingError):
        slicing.estimate(path)
    assert seen[1] == ("tree(manual)", part)
    assert seen[2] == ("tree(auto)", '<metadata key="wall_loops" value="4"/>')


def stl_triangle(size: float, binary: bool) -> bytes:
    points = [(0, 0, 0), (size, 0, 0), (0, size, size)]
    if binary:
        values = [0.0, 0.0, 1.0] + [float(v) for p in points for v in p]
        return bytes(80) + struct.pack("<I12fH", 1, *values, 0)
    return ("solid x\nfacet normal 0 0 1\nouter loop\n" + "".join(f"vertex {x} {y} {z}\n" for x, y, z in points)
            + "endloop\nendfacet\nendsolid x\n").encode()


@pytest.mark.parametrize("binary", [True, False])
@pytest.mark.parametrize("size,scaled", [(0.03, True), (30, False)])
def test_stl_in_meters_is_scaled(client, monkeypatch, tmp_path, binary, size, scaled):
    path = tmp_path / "teil.stl"
    path.write_bytes(stl_triangle(size, binary))
    seen = []
    run = slicing._run
    monkeypatch.setattr(slicing, "_run", lambda args, work, stop, deadline: (seen.append(args), run(args, work, stop, deadline))[1])
    assert slicing.estimate(path).grams == 20
    assert ("--scale" in seen[0]) == scaled


@pytest.mark.parametrize("content", [b"", b"solid x", b"vertex a b c", bytes(80) + b"\xff\xff\xff\xff"])
def test_unreadable_stl_is_not_scaled(tmp_path, content):
    path = tmp_path / "teil.stl"
    path.write_bytes(content)
    assert not slicing.saved_in_meters(path)


def test_console_message_replaces_generic_error(client, monkeypatch, tmp_path):
    orca = tmp_path / "orca-leer"
    orca.write_text("#!/bin/sh\necho '{\"error_string\": \"Failed slicing the model. Please verify.\"}' > result.json\n"
                    "echo 'No layers were detected.' >&2\necho >&2\nexit 156\n")
    orca.chmod(0o755)
    monkeypatch.setenv("ORCA_SLICER", str(orca))
    path = tmp_path / "teil.stl"
    path.write_bytes(stl_triangle(30, True))
    with pytest.raises(slicing.SlicingError, match="Fehler 156: No layers were detected"):
        slicing.estimate(path)


def big_3mf(path, extra=None):
    """Drei Teile in eigenen Dateien wie bei Bambu Studio; Teil 6 liegt zweimal auf der Platte."""
    with zipfile.ZipFile(path, "w") as zf:
        objects = "".join(f'<object id="{i}" type="model"><components><component p:path="/3D/Objects/o_{i}.model" '
                          f'objectid="1"/></components></object>' for i in (2, 4, 6))
        items = "".join(f'<item objectid="{i}" printable="1"/>' for i in (2, 4, 6, 6))
        zf.writestr("3D/3dmodel.model", f"<model><resources>{objects}</resources><build>{items}</build></model>")
        zf.writestr("3D/_rels/3dmodel.model.rels", "<Relationships>" + "".join(
            f'<Relationship Target="/3D/Objects/o_{i}.model" Id="r{i}"/>' for i in (2, 4, 6)) + "</Relationships>")
        for i in (2, 4, 6):
            zf.writestr(f"3D/Objects/o_{i}.model", "x" * 400)
        zf.writestr("Metadata/model_settings.config", "<config>" + "".join(
            f'<object id="{i}"><part id="1"></part></object>' for i in (2, 4, 6)) + "<plate>" + "".join(
            f'<model_instance><metadata key="object_id" value="{i}"/></model_instance>' for i in (2, 4, 6))
            + '</plate><assemble><assemble_item object_id="2"/><assemble_item object_id="6"/></assemble></config>')
        for name in extra or []:
            zf.writestr(name, "x")


def test_big_3mf_is_sliced_in_portions(client, monkeypatch, tmp_path):
    path = tmp_path / "gross.3mf"
    big_3mf(path, ["Metadata/cut_information.xml"])
    assert slicing.split_3mf(path) == []  # klein genug
    monkeypatch.setattr(slicing, "SPLIT_BYTES", 1000)
    monkeypatch.setattr(slicing, "PORTION_BYTES", 900)
    copies = []
    run = slicing._run

    def spy(args, work, stop, deadline):
        with zipfile.ZipFile(args[-1]) as zf:
            copies.append({n: zf.read(n).decode() for n in zf.namelist()})
        return run(args, work, stop, deadline)

    monkeypatch.setattr(slicing, "_run", spy)
    result = slicing.estimate(path)
    assert result.grams == 40 and result.parts[0] == {"name": "Rad <b>", "count": 4, "grams": 12}
    first, second = copies
    assert set(first) == {"3D/3dmodel.model", "3D/_rels/3dmodel.model.rels", "Metadata/model_settings.config",
                          "3D/Objects/o_2.model", "3D/Objects/o_4.model"}
    assert "3D/Objects/o_6.model" in second and "3D/Objects/o_2.model" not in second
    assert second["3D/3dmodel.model"].count('<item objectid="6"') == 2 and 'id="2"' not in second["3D/3dmodel.model"]
    assert second["3D/_rels/3dmodel.model.rels"].count("<Relationship ") == 1
    settings = second["Metadata/model_settings.config"]
    assert settings == ('<config><object id="6"><part id="1"></part></object><plate><model_instance><metadata '
                        'key="object_id" value="6"/></model_instance></plate><assemble><assemble_item object_id="6"/>'
                        '</assemble></config>')


def test_big_3mf_with_numbered_extras_stays_whole(monkeypatch, tmp_path):
    path = tmp_path / "gross.3mf"
    big_3mf(path, ["Metadata/layer_heights_profile.txt"])
    monkeypatch.setattr(slicing, "SPLIT_BYTES", 1000)
    monkeypatch.setattr(slicing, "PORTION_BYTES", 900)
    assert slicing.split_3mf(path) == []
