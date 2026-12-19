# 3D-Druckvorlagen

Private Web-App zum Ablegen und Wiederfinden von 3D-Druckdateien (STL, 3MF, …) mit Titel, Beschreibung, Tags und Status.

## Stand

- [x] Schritt 1: Grundgerüst (Hochladen, Übersicht, Detailseite, Download, Tags, Status)
- [x] Schritt 2: Ordner-Import (Ordner → Tags, Bündel-Ordner, Status „zu drucken“)
- [ ] Schritt 3: 3D-Vorschau und Vorschaubilder
- [ ] Schritt 4: Filter/Suche, Bearbeiten/Löschen, Installation als LXC-Container auf Proxmox

## Lokal starten

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --reload
```

Dann http://localhost:8000 öffnen. Datenbank (SQLite) und Dateien landen im Ordner `data/`
(änderbar über die Umgebungsvariable `DATA_DIR`).

## Ordner importieren

Unter „Ordner importieren“ einen ganzen Modell-Ordner auswählen (z. B. aus der iCloud). Die Seite zeigt
vorher, welche Modelle mit welchen Tags entstehen:

- Jede 3D-Datei wird ein Modell; gleichnamige Dateien (`teil.3mf`, `teil.stl`, `teil.jpg`) werden zusammengefasst.
- Ordnernamen werden zu Tags. Ordner mit „zu drucken“ im Namen setzen den Status „zu drucken“.
- Thingiverse-Downloads (Ordner mit `files/`) und Printables-Downloads (`…_files`) werden automatisch
  ein Modell; weitere Ordner lassen sich per Haken zu einem Modell zusammenfassen.
- Ordner umbenennen: `Alt = Neu` (oder `Alt =` für „kein Tag“).
- Bereits importierte Dateien werden beim erneuten Import übersprungen.

Regeln im Detail: `app/importer.py`.

## Tests

```bash
.venv/bin/pytest
```

## Aufbau

- `app/main.py` – Routen (FastAPI)
- `app/models.py` – Datenmodell: Modell, Datei, Tag
- `app/importer.py` – Regeln für den Ordner-Import
- `app/storage.py` – Dateiablage unter `data/files/<modell-id>/`, Tag-Hilfen
- `app/templates/`, `app/static/` – Oberfläche
