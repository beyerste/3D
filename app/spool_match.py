"""Sucht zu den Filamenten eines Modells die passenden Spulen im Lager."""

import json
from dataclasses import asdict, dataclass

from .colors import color_group
from .meta3mf import read_3mf_slices
from .models import File, Model, PrintJob, Spool
from .slicing import from_plates
from .storage import absolute_path


@dataclass
class Need:
    """Ein benötigtes Filament und die dafür gewählte Spule."""

    type: str  # "" = unbekannt
    color: str  # "#RRGGBB", "" = unbekannt
    grams: float | None  # None = unbekannt
    spool: Spool | None = None  # bei gesetztem problem nur ein Vorschlag
    problem: str = ""  # warum nachgefragt werden muss; leer = eindeutig

    @property
    def label(self) -> str:
        return " ".join(p for p in (self.type, color_group(self.color) if self.color else "") if p) or "Filament"


@dataclass
class Change:
    """Im Druckauftrag gewünschte Abweichung: statt des Filaments der Vorlage ein anderes Material oder eine andere Farbe."""

    from_type: str  # Filament der Vorlage, wie in Need
    from_color: str
    type: str
    color: str
    name: str = ""  # Farbname der im Lager ausgesuchten Spule

    @property
    def label(self) -> str:
        color = self.name or (color_group(self.color) if self.color else "")
        return " ".join(p for p in (self.type, color) if p) or "Filament"

    @property
    def from_label(self) -> str:
        return Need(self.from_type, self.from_color, None).label


def job_changes(job: PrintJob) -> list[Change]:
    return [Change(**c) for c in json.loads(job.filament_changes or "[]")]


def dump_changes(changes: list[Change]) -> str:
    return json.dumps([asdict(c) for c in changes], ensure_ascii=False) if changes else ""


def pair_changes(needs: list[Need], changes: list[Change]) -> list[tuple[Need | None, Change | None]]:
    """Filamente der Vorlage mit den gewünschten Abweichungen, je Material und Farbe ein Paar.

    Die Filamente der Vorlage können sich nach dem Auftrag noch ändern, z. B. weil erst danach gesliced wurde.
    Ist dann eindeutig, was gemeint war, gilt die Abweichung weiter; sonst steht sie ohne Filament da.
    """
    by_key = {(c.from_type, c.from_color): c for c in changes}
    result: list[tuple[Need | None, Change | None]] = []
    for key, need in {(n.type, n.color): n for n in needs}.items():
        result.append((need, by_key.pop(key, None)))
    if len(by_key) == len(result) == 1 and result[0][1] is None:
        return [(result[0][0], by_key.popitem()[1])]
    return result + [(None, change) for change in by_key.values()]


def job_needs(job: PrintJob) -> list[Need]:
    """Wie model_needs, aber mit den im Auftrag gewünschten Materialien und Farben."""
    needs = model_needs(job.model)
    pairs = pair_changes(needs, job_changes(job))
    wanted = {(need.type, need.color): change for need, change in pairs if need and change}
    result = []
    for need in needs:
        change = wanted.get((need.type, need.color))
        result.append(Need(change.type, change.color, need.grams) if change else need)
    # Nicht mehr zuzuordnen: ohne Menge aufführen, damit vor dem Abziehen nachgefragt wird
    return result + [Need(change.type, change.color, None) for need, change in pairs if need is None]


def _file_filaments(file: File) -> list[dict]:
    """Filamente einer Datei; ohne Berechnung (noch offen oder kein OrcaSlicer) die Slicer-Werte aus der 3MF."""
    if file.grams:
        return file.estimate.get("filaments") or [{"type": "", "color": "", "grams": file.grams}]
    if file.is_3mf:
        result = from_plates(read_3mf_slices(absolute_path(file.stored_path)))
        return result.filaments or ([{"type": "", "color": "", "grams": result.grams}] if result.grams else [])
    return []


def model_needs(model: Model) -> list[Need]:
    """Verbrauch für das ganze Modell, je Material und Farbe eine Zeile."""
    material = model.filament_list[0] if len(model.filament_list) == 1 else ""
    grams: dict[tuple[str, str], float] = {}
    unknown = False
    for file in model.gram_files:
        filaments = _file_filaments(file)
        unknown = unknown or not filaments
        for used in filaments:
            key = (used["type"] or material, used["color"].upper())
            grams[key] = grams.get(key, 0) + used["grams"]
    if model.grams_manual:
        # Eigener Wert: Anteile der Filamente beibehalten
        total = sum(grams.values())
        if not total:
            grams, total = {(material, ""): 1.0}, 1.0
        grams = {key: amount * model.grams_manual / total for key, amount in grams.items()}
        unknown = False
    needs = [Need(type_, color, round(amount, 1)) for (type_, color), amount in grams.items() if amount >= 0.05]
    if unknown or not needs:
        # Mindestens eine Datei ohne Menge: den fehlenden Teil muss der Benutzer ergänzen
        needs.append(Need(material, "", None))
    return needs


def _same_material(spool: Spool, type_: str) -> bool:
    """Slicer kennen nur Grundtypen: "PLA" passt auch zu "PLA MATTE" und "PLA+", aber nicht zu "PLA-CF"."""
    material, type_ = spool.material.upper(), type_.upper()
    return material == type_ or material.startswith((type_ + " ", type_ + "+"))


def _distance(a: str, b: str) -> int:
    return sum((int(a[i : i + 2], 16) - int(b[i : i + 2], 16)) ** 2 for i in (1, 3, 5))


def _matching(spools: list[Spool], color: str) -> list[Spool]:
    """Spulen mit genau dieser Farbe, sonst die mit dem gleichen Grundton (Slicer-Farben sind oft nur ungefähr)."""
    exact = [s for s in spools if s.color.upper() == color]
    return exact or [s for s in spools if s.color_group == color_group(color)]


def missing_in_changer(needs: list[Need], loaded: list[Spool]) -> list[str]:
    """Filamente, für die keine passende Spule im Filamentwechsler liegt; unbekannte bleiben außen vor."""
    missing = []
    for need in needs:
        same = [s for s in loaded if _same_material(s, need.type)]
        if need.type and not (_matching(same, need.color) if need.color else same):
            missing.append(need.label)
    return list(dict.fromkeys(missing))


def assign_spools(needs: list[Need], spools: list[Spool], printer_id: int | None = None) -> None:
    """Jedem Filament eine Spule zuordnen; wo das nicht eindeutig geht, steht der Grund in need.problem.

    spools: nicht leere Spulen in der Reihenfolge, in der sie aufgebraucht werden sollen (_spool_order).
    printer_id: Drucker des Auftrags; passende Spulen in seinem Filamentwechsler gehen vor.
    """
    left = {s.id: s.remaining_grams for s in spools}
    for need in needs:
        same = [s for s in spools if _same_material(s, need.type)] if need.type else []
        if need.type and not same:
            need.problem = f"kein {need.type} im Lager"
        elif not need.type or not need.color:
            need.problem = "Farbe unbekannt" if need.type else "Material und Farbe unbekannt"
        else:
            loaded = [s for s in same if printer_id is not None and s.printer_id == printer_id]
            matching = _matching(loaded, need.color) or _matching(same, need.color)
            matching.sort(key=lambda s: _distance(s.color, need.color))  # stabil: gleiche Farben bleiben sortiert
            enough = [s for s in matching if left[s.id] >= (need.grams or 0)]
            if not matching:
                need.problem = "Farbe nicht im Lager"
            elif len({(s.material.upper(), s.color.upper()) for s in matching}) > 1:
                need.problem = "mehrere ähnliche Spulen im Lager"
                need.spool = (enough or matching)[0]
            elif not enough:
                need.problem = "auf keiner passenden Spule ist genug"
                need.spool = max(matching, key=lambda s: left[s.id])
            else:
                need.spool = enough[0]
        if need.grams is None:
            need.problem = "Menge unbekannt" + (f", {need.problem}" if need.problem else "")
        elif need.spool:
            left[need.spool.id] -= need.grams
