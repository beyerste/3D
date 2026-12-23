"""Filamentmenge: Profile, Hintergrundarbeit und Anzeige, mit einem nachgebauten OrcaSlicer."""

import io
import json
import stat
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
    assert "Nicht berechenbar" in page and "Neu berechnen" in page
    assert client.post(url + "/filamentmenge", follow_redirects=False).status_code == 303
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
        "wall_loops": "4", "sparse_infill_density": ["25%"], "post_process": ["rm -rf /"], "brim_type": "x;y\n",
        "nozzle_diameter": ["0.6"], "filament_type": ["PLA", "PETG"],
        "filament_density": ["1.24", "1.24", "1.27", "1.27"],  # zwei Düsen: je Filament zwei Werte
    })
    assert process["wall_loops"] == "4" and process["sparse_infill_density"] == "25%"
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
