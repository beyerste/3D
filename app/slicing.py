"""Filamentmenge einer 3MF- oder STL-Datei mit OrcaSlicer (Kommandozeile, ohne Oberfläche) schätzen.

Die Dateien werden nicht direkt an OrcaSlicer gegeben: Projekteinstellungen aus Bambu Studio bringen die
Kommandozeile zum Absturz (Stand 2.5.4). Stattdessen wird eine Kopie ohne diese Einstellungen gesliced, und nur
die für die Menge wichtigen Werte (WANTED_PROCESS, WANTED_FILAMENT) kommen über eigene Profile dazu.
"""

import json
import os
import re
import shutil
import signal
import struct
import subprocess
import tempfile
import threading
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import data_dir
from .meta3mf import ZIP_ERRORS, SlicedPlate, read_3mf_slices

SLICEABLE = {".3mf", ".stl"}
TIMEOUT_SECONDS = 45 * 60
METER_LIMIT = 0.5  # Millimeter; so kleine Teile lassen sich nicht drucken
MAX_FILAMENTS = 32
MAX_PARTS = 500  # so viele Einzelteile werden höchstens gespeichert

# Von deploy/install.sh angelegt; fehlt die Datei, ist die Berechnung abgeschaltet
DEFAULT_COMMAND = "/opt/orcaslicer/orca-slicer"

# Werte für STL-Dateien und für 3MF-Dateien ohne Einstellungen: "0.20mm Standard" aus Bambu Studio
DEFAULT_PROCESS = {
    "layer_height": "0.2",
    "initial_layer_print_height": "0.2",
    "wall_loops": "2",
    "wall_generator": "classic",
    "top_shell_layers": "5",
    "top_shell_thickness": "1",
    "bottom_shell_layers": "3",
    "bottom_shell_thickness": "0",
    "sparse_infill_density": "15%",
    "sparse_infill_pattern": "grid",
    "line_width": "0.42",
    "initial_layer_line_width": "0.5",
    "inner_wall_line_width": "0.45",
    "outer_wall_line_width": "0.42",
    "internal_solid_infill_line_width": "0.42",
    "sparse_infill_line_width": "0.45",
    "top_surface_line_width": "0.42",
    "enable_support": "0",
}

# Aus der 3MF übernommene Einstellungen. Bewusst eine feste Auswahl, siehe oben.
WANTED_PROCESS = """
    layer_height initial_layer_print_height wall_loops wall_generator infill_wall_overlap spiral_mode
    top_shell_layers bottom_shell_layers top_shell_thickness bottom_shell_thickness
    top_surface_pattern bottom_surface_pattern sparse_infill_density sparse_infill_pattern
    line_width initial_layer_line_width inner_wall_line_width outer_wall_line_width internal_solid_infill_line_width
    sparse_infill_line_width top_surface_line_width support_line_width
    enable_support support_type support_style support_threshold_angle support_on_build_plate_only
    support_base_pattern support_base_pattern_spacing support_interface_top_layers support_interface_bottom_layers
    support_interface_spacing support_top_z_distance support_bottom_z_distance support_object_xy_distance
    tree_support_wall_count brim_type brim_width skirt_loops raft_layers
""".split()
WANTED_FILAMENT = """
    filament_type filament_density filament_diameter filament_flow_ratio
    nozzle_temperature nozzle_temperature_initial_layer
""".split()

# Übliche Dichten in g/cm³ für Dateien ohne Filamentangaben
DENSITIES = {
    "PLA": 1.24, "PETG": 1.27, "PET": 1.29, "ABS": 1.04, "ASA": 1.07, "TPU": 1.21, "PC": 1.2,
    "PA": 1.14, "PVA": 1.23, "HIPS": 1.04, "PP": 0.9,
}

_SAFE_VALUE = re.compile(r"[\w.%+\-() ]{1,60}")
_LOCKED_PLATE = re.compile(rb'(<metadata\s+key="locked"\s+value=)"true"')
_EMPTY_FIRST_LAYER = "empty first layer"
# Eigene Stützeinstellungen einzelner Teile haben Vorrang vor denen im Prozess
_PART_SUPPORTS = re.compile(
    rb'<metadata\s+key="(?:enable_support|support_type|support_style|support_threshold_angle|support_on_build_plate_only'
    rb'|support_critical_regions_only|raft_layers)"\s+value="[^"]*"\s*/>'
)
# Wenn ein Teil das Bett sonst kaum berührt; "manual" stützt nur bemalte Stellen
FORCED_SUPPORTS = {
    "enable_support": "1", "support_type": "tree(auto)", "support_style": "tree_hybrid",
    "support_threshold_angle": "30", "support_on_build_plate_only": "0",
}
_VARIABLE_LAYERS = "metadata/layer_heights_profile.txt"


class SlicingError(Exception):
    """OrcaSlicer konnte die Datei nicht slicen."""


class OutOfMemory(SlicingError):
    """OrcaSlicer wurde vom System beendet, meist wegen zu wenig Arbeitsspeicher."""


class Stopped(Exception):
    """Der Server wird beendet; die Datei kommt beim nächsten Start wieder an die Reihe."""


@dataclass
class Estimate:
    """Ergebnis der Berechnung; details() wird als JSON bei der Datei gespeichert."""

    grams: float
    support: float = 0.0
    filaments: list[dict] = field(default_factory=list)  # {"type", "color", "grams", "meters"}
    parts: list[dict] = field(default_factory=list)  # {"name", "count", "grams"}, Menge aller Exemplare

    def details(self) -> str:
        return json.dumps({k: v for k, v in asdict(self).items() if k != "grams"})


def from_plates(plates: list[SlicedPlate]) -> Estimate:
    """Werte einer bereits geslicten 3MF; Teile und Stützmaterial stehen dort nicht drin."""
    filaments: dict[tuple, dict] = {}
    for used in (f for p in plates for f in p.filaments if f["grams"]):
        entry = filaments.setdefault((used["type"], used["color"]), {**used, "grams": 0.0, "meters": 0.0})
        entry["grams"] += used["grams"]
    return Estimate(sum(p.grams for p in plates), filaments=list(filaments.values()))


def _number(value) -> float:
    return float(value) if isinstance(value, (int, float)) and 0 <= value < 1e9 else 0.0


def read_statistics(folder: Path, profiles: list[dict], settings: dict) -> Estimate | None:
    """Die von --export-statistics geschriebenen Dateien (eine je Platte) zusammenfassen."""
    colors = settings.get("filament_colour")
    colors = colors if isinstance(colors, list) else []
    result = Estimate(0.0)
    filaments: dict[int, dict] = {}
    parts: dict[str, dict] = {}
    for path in sorted(folder.glob("plate_*.statistics.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            for used in data["summary"]["filaments"]:
                index = int(used["id"]) - 1
                if index not in filaments:
                    color = str(colors[index])[:7] if 0 <= index < len(colors) else ""
                    filaments[index] = {
                        "type": profiles[index]["filament_type"][0].upper() if 0 <= index < len(profiles) else "",
                        "color": color if re.fullmatch(r"#[0-9A-Fa-f]{6}", color) else "",
                        "grams": 0.0, "meters": 0.0,
                    }
                filaments[index]["grams"] += _number(used["weight"])
                filaments[index]["meters"] += _number(used["length"]) / 1000
                result.support += _number(used["support"]["weight"])
            for part in data.get("objects", []):
                name = str(part["name"])[:200]
                if name in parts or len(parts) < MAX_PARTS:
                    entry = parts.setdefault(name, {"name": name, "count": 0, "grams": 0.0})
                    entry["count"] += 1
                    entry["grams"] += _number(part["weight"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
    result.filaments = [f for _, f in sorted(filaments.items()) if f["grams"]]
    result.parts = sorted(parts.values(), key=lambda p: -p["grams"])
    result.grams = sum(f["grams"] for f in result.filaments)
    for entry in result.filaments + result.parts:
        entry.update({k: round(v, 2) for k, v in entry.items() if isinstance(v, float)})
    result.support = round(result.support, 2)
    return result if result.grams else None


def command() -> str:
    return os.environ.get("ORCA_SLICER", DEFAULT_COMMAND)


def available() -> bool:
    return os.access(command(), os.X_OK) and Path(command()).is_file()


def is_sliceable(filename: str) -> bool:
    return Path(filename).suffix.lower() in SLICEABLE


def _first(value):
    return value[0] if isinstance(value, list) and value else value


def _safe(value) -> str | None:
    text = str(value) if isinstance(value, (str, int, float)) else ""
    return text if _SAFE_VALUE.fullmatch(text) else None


def _read_settings(path: Path) -> dict:
    """Projekteinstellungen (Bambu Studio, OrcaSlicer) aus der 3MF; leer, wenn es keine gibt."""
    try:
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.filename.lower() == "metadata/project_settings.config" and info.file_size < 5_000_000:
                    settings = json.loads(zf.read(info))
                    return settings if isinstance(settings, dict) else {}
    except ZIP_ERRORS:
        pass
    return {}


def _has_variable_layers(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as zf:
            return any(name.lower() == _VARIABLE_LAYERS for name in zf.namelist())
    except ZIP_ERRORS:
        return False


def _copy_without_settings(source: Path, target: Path, part_supports: bool = True) -> None:
    """3MF ohne Projekteinstellungen kopieren; Bilder und Beilagen braucht OrcaSlicer nicht."""
    try:
        with zipfile.ZipFile(source) as src, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as dst:
            for info in src.infolist():
                name = info.filename.lower()
                if info.is_dir() or name == "metadata/project_settings.config" or name.startswith("auxiliaries/"):
                    continue
                if name.endswith((".png", ".gcode")):
                    continue
                if name == "metadata/model_settings.config" and info.file_size < 50_000_000:
                    # Gesperrte Platten ordnet OrcaSlicer nicht neu an; ihre Teile lägen dann neben dem Druckbett
                    content = _LOCKED_PLATE.sub(rb'\1"false"', src.read(info))
                    dst.writestr(info.filename, content if part_supports else _PART_SUPPORTS.sub(b"", content))
                    continue
                with src.open(info) as reader, dst.open(info.filename, "w", force_zip64=True) as writer:
                    shutil.copyfileobj(reader, writer, 1024 * 1024)
    except OSError:
        raise  # z. B. kein Platz mehr
    except ZIP_ERRORS as exc:
        raise SlicingError("Die 3MF-Datei ist beschädigt") from exc


def build_profiles(settings: dict, material: str = "") -> tuple[dict, dict, list[dict]]:
    """Maschine, Prozess und Filamente für OrcaSlicer.

    Das Druckbett ist absichtlich riesig: OrcaSlicer ordnet darauf alle Teile neu an, damit Plattengrenzen
    die Berechnung nicht verhindern. Auf die Menge hat das keinen Einfluss.
    """
    common = {"from": "User", "version": "2.5.4.0", "instantiation": "true"}
    machine = {
        **common, "type": "machine", "name": "Schaetzung", "printer_technology": "FFF", "gcode_flavor": "marlin",
        "nozzle_diameter": [_safe(_first(settings.get("nozzle_diameter"))) or "0.4"],
        "printable_area": ["0x0", "1000x0", "1000x1000", "0x1000"], "printable_height": "1000",
        "single_extruder_multi_material": "1", "use_relative_e_distances": "1", "layer_change_gcode": "G92 E0",
        "machine_start_gcode": "G28", "change_filament_gcode": "T[next_extruder]",
    }
    process = {
        **common, "type": "process", "name": "Schaetzung Prozess", "compatible_printers": ["Schaetzung"],
        **DEFAULT_PROCESS,
    }
    for key in WANTED_PROCESS:
        value = _safe(_first(settings.get(key)))
        if value is not None:
            process[key] = value
    process["enable_prime_tower"] = "0"

    types = settings.get("filament_type")
    if not isinstance(types, list) or not types:
        types = settings.get("filament_colour")  # manche 3MF nennen keinen Filamenttyp; Farben gibt es gleich viele
    slots = len(types) if isinstance(types, list) and types else 1
    filaments = []
    for i in range(min(slots, MAX_FILAMENTS)):
        filament = {**common, "type": "filament", "name": f"Filament {i + 1}", "compatible_printers": ["Schaetzung"]}
        for key in WANTED_FILAMENT:
            values = settings.get(key)
            if not isinstance(values, list) or not values:
                continue
            # Drucker mit mehreren Düsen speichern mehrere Werte je Filament hintereinander
            value = _safe(values[i * len(values) // slots] if len(values) >= slots else values[0])
            if value is not None:
                filament[key] = [value]
        if "filament_type" not in filament:
            filament["filament_type"] = [material or "PLA"]
        if "filament_density" not in filament:
            base = re.match(r"[A-Z]+", filament["filament_type"][0].upper())
            filament["filament_density"] = [str(DENSITIES.get(base.group() if base else "", 1.24))]
        filaments.append(filament)
    return machine, process, filaments


def _stl_vertices(path: Path):
    """Eckpunkte einer binären oder Text-STL."""
    size = path.stat().st_size
    with path.open("rb") as f:
        head = f.read(84)
        if len(head) == 84 and size >= 84 + 50 * struct.unpack("<I", head[80:])[0] > 84:
            for _ in range(struct.unpack("<I", head[80:])[0]):
                values = struct.unpack("<12f", f.read(50)[:48])
                yield from (values[3:6], values[6:9], values[9:12])
            return
        f.seek(0)
        for line in f:
            words = line.split()
            if len(words) == 4 and words[0].lower() == b"vertex":
                yield tuple(float(w) for w in words[1:])


def saved_in_meters(path: Path) -> bool:
    """STL kennt keine Einheit. Ist das ganze Teil kleiner als METER_LIMIT, sind es Meter statt Millimeter."""
    low, high = [float("inf")] * 3, [float("-inf")] * 3
    try:
        for vertex in _stl_vertices(path):
            for axis, value in enumerate(vertex):
                low[axis], high[axis] = min(low[axis], value), max(high[axis], value)
                if high[axis] - low[axis] >= METER_LIMIT:
                    return False  # der Normalfall, meist schon nach wenigen Punkten
    except (OSError, ValueError, struct.error):
        return False
    return max(h - l for h, l in zip(high, low)) > 0


def _child_setup() -> None:
    """Die Berechnung soll die Webseite nicht bremsen und bei Speichermangel zuerst beendet werden."""
    os.nice(19)
    try:
        Path("/proc/self/oom_score_adj").write_text("1000")
    except OSError:
        pass


def _run(args: list[str], cwd: Path, stop: threading.Event | None) -> int:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(cwd), "TMPDIR": str(cwd), "XDG_RUNTIME_DIR": str(cwd)}
    with (cwd / "meldungen.txt").open("wb") as messages:
        process = subprocess.Popen(
            args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=messages,
            preexec_fn=_child_setup,
        )
    waited = 0.0
    try:
        while True:
            try:
                return process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                waited += 0.5
            if stop is not None and stop.is_set():
                raise Stopped
            if waited >= TIMEOUT_SECONDS:
                raise SlicingError(f"Nach {TIMEOUT_SECONDS // 60} Minuten abgebrochen")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def _error_text(folder: Path, code: int) -> str:
    """Fehlermeldung von OrcaSlicer (result.json), sonst nur die Nummer."""
    try:
        text = str(json.loads((folder / "result.json").read_text(errors="replace"))["error_string"]).strip()
    except (OSError, ValueError, KeyError, TypeError):
        text = ""
    if text.startswith("Failed slicing the model"):
        # Nichtssagend; die eigentliche Ursache gibt OrcaSlicer nur auf der Konsole aus
        try:
            lines = (folder / "meldungen.txt").read_text(errors="replace")[-5000:].splitlines()
        except OSError:
            lines = []
        text = next((x.strip() for x in reversed(lines) if x.strip() and "XDG_RUNTIME_DIR" not in x), text)
    return f"OrcaSlicer meldet Fehler {code}" + (f": {text}" if text else "")


def estimate(path: Path, material: str = "", stop: threading.Event | None = None) -> Estimate:
    """Filamentmenge für alle druckbaren Teile der Datei, ohne Spülabfall beim Farbwechsel."""
    suffix = path.suffix.lower()
    # Nicht nach /tmp: das liegt unter Debian 13 im Arbeitsspeicher, G-Code kann aber sehr groß werden
    work_root = data_dir() / "tmp"
    work_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="orca-", dir=work_root) as tmp:
        work = Path(tmp)
        model = work / f"modell{suffix}"
        settings: dict = {}
        if suffix == ".3mf":
            settings = _read_settings(path)
            _copy_without_settings(path, model)
        else:
            shutil.copyfile(path, model)
        machine, process, filaments = build_profiles(settings, material)
        if process.get("support_type", "").startswith("tree") and suffix == ".3mf" and _has_variable_layers(path):
            # Organische Baumstützen (Standard) lehnt OrcaSlicer bei variabler Schichthöhe ab
            if process.get("support_style", "default") in ("default", "organic", "tree_organic"):
                process["support_style"] = "tree_hybrid"
        (work / "maschine.json").write_text(json.dumps(machine))
        for i, filament in enumerate(filaments):
            (work / f"filament{i}.json").write_text(json.dumps(filament))
        args = [
            # --no-check wirkt nur, wenn es vor --slice steht
            command(), "--no-check", "--slice", "0", "--arrange", "1", "--allow-newer-file",
            "--allow-mix-temp", "--export-statistics",
            "--load-settings", f"{work}/maschine.json;{work}/prozess.json",
            "--load-filaments", ";".join(f"{work}/filament{i}.json" for i in range(len(filaments))),
            "--outputdir", str(work), "--export-3mf", "ergebnis.3mf", str(model),
        ]
        if suffix == ".stl" and saved_in_meters(path):
            args[1:1] = ["--scale", "1000"]
        # In 3MF-Dateien darf ein Teil absichtlich ins Bett ragen; der untere Teil wird dann nicht gedruckt.
        # Erst wenn die erste Schicht so leer bleibt, wird es aufs Bett gesetzt, dann gestützt und zuletzt mit Raft gerechnet.
        attempts = [(["--ensure-on-bed"], {}), (["--ensure-on-bed"], FORCED_SUPPORTS),
                    (["--ensure-on-bed"], {**FORCED_SUPPORTS, "raft_layers": "2"})]
        if suffix == ".3mf":
            attempts.insert(0, ([], {}))
        for options, extra in attempts:
            if extra and suffix == ".3mf":
                _copy_without_settings(path, model, part_supports=False)
            (work / "prozess.json").write_text(json.dumps({**process, **extra}))
            (work / "result.json").unlink(missing_ok=True)
            code = _run([args[0], *options, *args[1:]], work, stop)
            if code == 0 or _EMPTY_FIRST_LAYER not in _error_text(work, code):
                break
        if code == -signal.SIGTERM:
            raise Stopped  # der ganze Dienst wird beendet
        if code in (-9, 137):
            raise OutOfMemory("Zu wenig Arbeitsspeicher")
        grams = sum(p.grams for p in read_3mf_slices(work / "ergebnis.3mf"))
        if code != 0 or grams <= 0:
            raise SlicingError(_error_text(work, code))
        result = read_statistics(work, filaments, settings) or Estimate(grams)
        result.grams = round(grams, 2)
        if suffix != ".3mf":
            result.parts = []  # eine STL ist ein einziges Teil
        return result
