"""Neue Version auf GitHub erkennen: installierten Commit mit dem Stand vergleichen, den install.sh holt."""

import http.client
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from .config import data_dir

log = logging.getLogger("uvicorn.error")

REPO = "beyerste/3D"
BRANCH = "main"
REPO_URL = f"https://github.com/{REPO}"
API_URL = f"https://api.github.com/repos/{REPO}"
UPDATE_COMMAND = f'bash -c "$(wget -qO- https://raw.githubusercontent.com/{REPO}/{BRANCH}/deploy/install.sh)"'

CHECK_SECONDS = 6 * 3600
RETRY_SECONDS = 3600
PAGE_SIZE = 100
MAX_PAGES = 10

# Woher Updates kommen: jeder neue Stand auf main oder nur veröffentlichte Versionen
CHANNELS = {"main": "Zweig main", "version": "Letzte Version"}

# Wie im Changelog (release-please-config.json); alles andere sind interne Änderungen
SECTIONS = {
    "feat": "Neue Funktionen",
    "fix": "Fehlerbehebungen",
    "perf": "Schneller",
    "revert": "Zurückgenommen",
}
_TITLE = re.compile(r"(\w+)(?:\([^)]*\))?!?:\s*(.+)")
_RELEASE = re.compile(r"chore: Release (\d+\.\d+\.\d+)")
_PR = re.compile(r"\s*\(#(\d+)\)$")


class CheckError(Exception):
    """Prüfung nicht möglich; der Text ist für die Anzeige gedacht."""


@dataclass(frozen=True)
class Change:
    kind: str
    text: str
    url: str
    day: datetime


@dataclass(frozen=True)
class Update:
    """Was auf GitHub seit dem installierten Stand dazugekommen ist, Neuestes zuerst."""

    changes: tuple[Change, ...] = ()
    internal: int = 0
    version: str = ""  # neueste veröffentlichte Version darin, falls es eine gibt
    newer_than: str = ""  # installiert ist schon mehr als diese letzte Version

    @property
    def available(self) -> bool:
        return bool(self.changes or self.version)

    @property
    def sections(self) -> list[tuple[str, list[Change]]]:
        groups = [(title, [c for c in self.changes if c.kind == kind]) for kind, title in SECTIONS.items()]
        return [(title, changes) for title, changes in groups if changes]


@dataclass(frozen=True)
class Run:
    """Letzter Lauf des Updates, das über die Seite gestartet wurde."""

    status: str = ""  # "", wartet, läuft, fertig, fehler
    log: str = ""
    at: datetime | None = None

    @property
    def active(self) -> bool:
        return self.status in ("wartet", "läuft")


@dataclass(frozen=True)
class State:
    update: Update | None = None  # None: noch nie erfolgreich geprüft
    checked_at: datetime | None = None  # letzte erfolgreiche Prüfung
    error: str = ""


def read_commit(root: Path) -> str:
    """Commit des Checkouts ohne git-Aufruf: das Verzeichnis gehört root, git verweigert es dem Dienst-Benutzer."""
    git = root / ".git"
    try:
        head = (git / "HEAD").read_text().strip()
        if not head.startswith("ref: "):
            return head
        ref = head.removeprefix("ref: ")
        if (git / ref).is_file():
            return (git / ref).read_text().strip()
        for line in (git / "packed-refs").read_text().splitlines():
            if line.endswith(f" {ref}"):
                return line.split()[0]
    except OSError:
        pass
    return ""


# Beim Start gelesen: install.sh tauscht erst den Code aus und startet den Dienst danach neu
COMMIT = read_commit(Path(__file__).parent.parent)

_state = State()
_lock = threading.Lock()
_stop = threading.Event()
_thread: threading.Thread | None = None


def state() -> State:
    return _state


def auto_check() -> bool:
    """Regelmäßig prüfen? Mit UPDATE_CHECK=0 fragt die Seite GitHub nur noch auf Knopfdruck."""
    return os.environ.get("UPDATE_CHECK", "1") != "0"


def _channel_file() -> Path:
    """Auch deploy/install.sh liest diese Datei, damit der Update-Befehl für beide Wege gleich bleibt."""
    return data_dir() / "update-kanal"


def channel() -> str:
    try:
        name = _channel_file().read_text().strip()
    except OSError:
        return "main"
    return name if name in CHANNELS else "main"


def set_channel(name: str) -> None:
    """Auswahl speichern. Das bisherige Ergebnis galt für den anderen Weg und wird verworfen."""
    global _state
    with _lock:
        if name != channel():
            _channel_file().write_text(name + "\n")
            _state = State()


# Der Dienst darf selbst kein Update machen. Er legt nur die Datei an, auf die
# 3d-druckvorlagen-update.path wartet; systemd startet dann deploy/update.sh als root.
# (Verknüpfung in multi-user.target.wants: nur vorhanden, solange der Dienst eingeschaltet ist)
UPDATE_UNIT = Path("/etc/systemd/system/multi-user.target.wants/3d-druckvorlagen-update.path")
UPDATE_LOG = Path("/var/log/3d-druckvorlagen-update.log")
START_SECONDS = 30
MAX_RUN_SECONDS = 2 * 3600
_END = re.compile(r"== Beendet: (\d+)\s*\Z")


def _request_file() -> Path:
    return data_dir() / "update-anfordern"


def can_install() -> bool:
    return UPDATE_UNIT.is_file()


def request_install() -> None:
    _request_file().touch()


def last_run() -> Run:
    try:
        requested = _request_file().stat().st_mtime
        at = datetime.fromtimestamp(requested, timezone.utc)
        if time.time() - requested < START_SECONDS:
            return Run("wartet", at=at)
        return Run("fehler", "Der Update-Dienst auf dem Server hat nicht reagiert.", at)
    except OSError:
        pass
    try:
        text = UPDATE_LOG.read_text(errors="replace")
        written = UPDATE_LOG.stat().st_mtime
    except OSError:
        return Run()
    at = datetime.fromtimestamp(written, timezone.utc)
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    if end := _END.search(text):
        return Run("fertig" if end[1] == "0" else "fehler", text[: end.start()].strip(), at)
    # Ohne Endzeile läuft es noch, außer der Container wurde mittendrin beendet
    return Run("läuft" if time.time() - written < MAX_RUN_SECONDS else "fehler", text.strip(), at)


def _fetch(url: str) -> dict:
    request = urllib.request.Request(
        url, headers={"Accept": "application/vnd.github+json", "User-Agent": "3d-druckvorlagen"}
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def _parse(commits: list[dict]) -> Update:
    """Commits von GitHub (Älteste zuerst) in Änderungen übersetzen."""
    changes, internal, version = [], 0, ""
    for entry in reversed(commits):
        title = entry["commit"]["message"].split("\n", 1)[0].strip()
        if release := _RELEASE.match(title):
            version = version or release[1]
            continue
        match = _TITLE.match(title)
        if not match or match[1] not in SECTIONS:
            internal += 1
            continue
        text, url = match[2], f"{REPO_URL}/commit/{entry['sha']}"
        if pr := _PR.search(text):
            text, url = text[: pr.start()], f"{REPO_URL}/pull/{pr[1]}"
        day = datetime.fromisoformat(entry["commit"]["committer"]["date"].replace("Z", "+00:00"))
        changes.append(Change(match[1], text, url, day))
    return Update(tuple(changes), internal, version)


def _compare(commit: str) -> Update:
    if not commit:
        raise CheckError("Der installierte Stand ist nicht bekannt, weil die Seite nicht aus einem Git-Checkout läuft.")
    commits: list[dict] = []
    release = ""
    try:
        if channel() == "version":
            release = _fetch(f"{API_URL}/releases/latest")["tag_name"]
        for page in range(1, MAX_PAGES + 1):
            data = _fetch(f"{API_URL}/compare/{commit}...{release or BRANCH}?per_page={PAGE_SIZE}&page={page}")
            if data["status"] == "diverged":
                raise CheckError("Der installierte Stand enthält eigene Änderungen, die es auf GitHub nicht gibt.")
            if release and data["status"] == "behind":
                return Update(newer_than=release.removeprefix("v"))
            commits += data["commits"]
            if not data["commits"] or len(commits) >= data["total_commits"]:
                break
        found = _parse(commits)
        return replace(found, version=release.removeprefix("v")) if release and commits else found
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise CheckError("Der installierte Stand ist auf GitHub nicht zu finden.") from e
        if e.code in (403, 429):
            raise CheckError("GitHub nimmt gerade keine weiteren Anfragen an. Bitte später noch einmal versuchen.") from e
        raise CheckError(f"GitHub antwortet mit Fehler {e.code}.") from e
    except (OSError, http.client.HTTPException) as e:
        raise CheckError("GitHub ist gerade nicht erreichbar.") from e
    except (KeyError, TypeError, ValueError) as e:
        raise CheckError("Die Antwort von GitHub war nicht lesbar.") from e


def check() -> State:
    """Jetzt prüfen. Schlägt das fehl, bleibt das letzte Ergebnis neben der Fehlermeldung stehen."""
    global _state
    with _lock:
        try:
            _state = State(_compare(COMMIT), datetime.now(timezone.utc))
        except CheckError as e:
            log.warning("Prüfung auf neue Version: %s", e)
            _state = State(_state.update, _state.checked_at, str(e))
        return _state


def _loop() -> None:
    while not _stop.is_set():
        try:
            failed = bool(check().error)
        except Exception:
            log.exception("Prüfung auf neue Version abgebrochen")
            failed = True
        _stop.wait(RETRY_SECONDS if failed else CHECK_SECONDS)


def start() -> None:
    global _thread
    if auto_check() and (_thread is None or not _thread.is_alive()):
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="update-pruefung", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()
    if _thread is not None:
        _thread.join(timeout=1)
