"""Hintergrundarbeit: Filamentmenge aller 3MF- und STL-Dateien nacheinander berechnen."""

import json
import logging
import shutil
import threading
import time

from sqlalchemy import or_, select, update

from . import slicing
from .config import data_dir
from .db import open_session
from .meta3mf import read_3mf_slices
from .models import File, Model
from .storage import absolute_path

log = logging.getLogger("uvicorn.error")

IDLE_SECONDS = 60

_wake = threading.Event()
_stop = threading.Event()
_thread: threading.Thread | None = None

# Gerade berechnete Datei und Startzeit (time.monotonic), für die Anzeige
_current: tuple[int, float] | None = None


def current() -> tuple[int, int] | None:
    """(Datei-ID, Sekunden seit Beginn) der laufenden Berechnung."""
    running = _current
    return (running[0], int(time.monotonic() - running[1])) if running else None


# Von Hand gestartete Modelle, in dieser Reihenfolge vor allen anderen (nach einem Neustart egal)
_first: list[int] = []


def prioritize(model_id: int) -> None:
    """Dieses Modell als Nächstes berechnen, sobald die laufende Datei fertig ist."""
    if model_id not in _first:
        _first.append(model_id)
    wake()


def wake() -> None:
    """Neue Dateien sind da: nicht erst auf die nächste Runde warten."""
    _wake.set()


def sliceable():
    """Bedingung: 3MF- oder STL-Datei."""
    return or_(*(File.filename.ilike(f"%{suffix}") for suffix in sorted(slicing.SLICEABLE)))


def _next_file() -> tuple[int, str, str, str] | None:
    query = (
        select(File.id, File.filename, File.stored_path, Model.filaments)
        .join(Model, Model.id == File.model_id)
        .where(
            File.grams_state == "",
            Model.deleted_at.is_(None),
            sliceable(),
        )
        .order_by(File.id.desc())  # gerade Hochgeladenes zuerst, dann den Bestand
        .limit(1)
    )
    with open_session() as session:
        while _first:
            row = session.execute(query.where(Model.id == _first[0])).first()
            if row:
                return tuple(row)
            _first.pop(0)  # fertig
        row = session.execute(query).first()
    return tuple(row) if row else None


def process_next(stop: threading.Event | None = None) -> bool:
    """Eine Datei berechnen. False, wenn nichts (mehr) zu tun ist.

    Jede Datei bekommt danach einen Zustand, auch bei unerwarteten Fehlern. Sonst käme dieselbe Datei
    immer wieder an die Reihe und hielte alle anderen auf.
    """
    global _current
    job = _next_file()
    if job is None:
        return False
    file_id, filename, stored_path, filaments = job
    result: slicing.Estimate | None = None
    error = ""
    _current = (file_id, time.monotonic())
    try:
        path = absolute_path(stored_path)
        if filename.lower().endswith(".3mf"):
            result, state = slicing.from_plates(read_3mf_slices(path)), "datei"
        if result is None or not result.grams:
            result, state = None, "orca"
            result = slicing.estimate(path, filaments.split(",")[0], stop)
    except slicing.Stopped:
        raise
    except slicing.OutOfMemory:
        state = "speicher"
        log.warning("Filamentmenge: zu wenig Arbeitsspeicher für Datei %s", file_id)
    except (slicing.SlicingError, OSError, ValueError) as exc:
        state, error = "fehler", str(exc)
        log.warning("Filamentmenge: Datei %s nicht berechenbar (%s)", file_id, exc)
    except Exception as exc:
        # Beschädigte Dateien lösen je nach Schaden ganz verschiedene Fehler aus
        result, state, error = None, "fehler", f"Datei nicht lesbar: {exc}"
        log.exception("Filamentmenge: Datei %s nicht berechenbar", file_id)
    finally:
        _current = None
    details = result.details() if result else json.dumps({"error": error[:300]}) if error else ""
    with open_session() as session:
        # Nur eintragen, wenn die Datei noch da ist
        session.execute(update(File).where(File.id == file_id).values(
            grams=result.grams if result else None,
            grams_state=state,
            grams_details=details,
        ))
        session.commit()
    return True


def _loop() -> None:
    # Reste einer Berechnung, die z. B. ein Stromausfall unterbrochen hat
    for leftover in (data_dir() / "tmp").glob("orca-*"):
        shutil.rmtree(leftover, ignore_errors=True)
    while not _stop.is_set():
        _wake.clear()
        try:
            busy = slicing.available() and process_next(_stop)
        except slicing.Stopped:
            busy = False  # Datei bleibt offen und kommt nach dem Neustart wieder an die Reihe
        except Exception:
            log.exception("Filamentmenge: Berechnung unterbrochen")
            busy = False
        if not busy:
            _wake.wait(IDLE_SECONDS)


def start() -> None:
    global _thread
    if _thread is None or not _thread.is_alive():
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="filamentmenge", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()
    _wake.set()
    if _thread is not None:
        _thread.join(timeout=5)
