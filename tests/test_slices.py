"""Druckzeit und Filamentverbrauch aus geslicten 3MF-Dateien."""

import io
import zipfile

from app.main import _duration, _grams
from app.meta3mf import read_3mf_slices
from tests.test_rights import clients  # noqa: F401

PLATE_1 = """<plate>
  <metadata key="index" value="1"/>
  <metadata key="prediction" value="9300"/>
  <metadata key="weight" value="45.67"/>
  <object identify_id="1" name="Teil" skipped="false" />
  <filament id="1" tray_info_idx="GFA00" type="PLA" color="#FF0000FF" used_m="10" used_g="40.00" />
  <filament id="2" type="PETG" color="rot;}" used_m="1.9" used_g="5.67" />
</plate>"""
PLATE_2 = '<plate><metadata key="index" value="2"/><metadata key="prediction" value="1800"/><metadata key="weight" value="4"/></plate>'
HEADER = '<header><header_item key="X-BBL-Client-Type" value="slicer"/></header>'


def make(*plates) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model><resources/></model>")
        zf.writestr("Metadata/slice_info.config", f"<config>{HEADER}{''.join(plates)}</config>")
    return buf.getvalue()


def test_read(tmp_path):
    path = tmp_path / "a.3mf"
    path.write_bytes(make(PLATE_1, PLATE_2))
    first, second = read_3mf_slices(path)
    assert (first.index, first.seconds, first.grams) == (1, 9300, 45.67)
    assert first.filaments == [
        {"type": "PLA", "color": "#FF0000", "grams": 40.0},
        {"type": "PETG", "color": "", "grams": 5.67},
    ]
    assert (second.index, second.seconds, second.filaments) == (2, 1800, [])


def test_unsliced_or_broken(tmp_path):
    path = tmp_path / "a.3mf"
    path.write_bytes(make())  # so speichert Bambu Studio ohne Slicing
    assert read_3mf_slices(path) == []
    path.write_bytes(b"kaputt")
    assert read_3mf_slices(path) == []
    path.write_bytes(make('<plate><metadata key="prediction" value="nan"/><metadata key="weight" value="x"/></plate>'))
    assert read_3mf_slices(path) == []


def test_format():
    assert [_duration(s) for s in (20, 1800, 3600, 9300)] == ["1 Min.", "30 Min.", "1 Std.", "2 Std. 35 Min."]
    assert [_grams(g) for g in (4, 12.34, 123.4)] == ["4 g", "12,3 g", "123 g"]


def test_detail_page(clients):
    _, anna, _ = clients

    def upload(content):
        return anna.post("/models", data={"title": "A"}, files=[("files", ("a.3mf", io.BytesIO(content)))]).text

    page = upload(make(PLATE_1, PLATE_2))
    assert "3 Std. 5 Min. · 49,7 g" in page
    assert "Platte 1: 2 Std. 35 Min. · 45,7 g" in page and "Platte 2: 30 Min. · 4 g" in page
    assert "Druckzeit und Filament" not in upload(make())
