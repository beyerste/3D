# 3D-Druckvorlagen

Private Web-App zum Ablegen und Wiederfinden von 3D-Druckdateien (STL, 3MF, …) mit Titel, Beschreibung, Tags und Status.

## Stand

- [x] Schritt 1: Grundgerüst (Hochladen, Übersicht, Detailseite, Download, Tags, Status)
- [ ] Schritt 2: Import des Ordners „3D Modelle“ (Ordner → Tags)
- [ ] Schritt 3: 3D-Vorschau und Vorschaubilder
- [ ] Schritt 4: Filter/Suche, Bearbeiten/Löschen, Docker-Setup für Proxmox

## Lokal starten

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --reload
```

Dann http://localhost:8000 öffnen. Datenbank (SQLite) und Dateien landen im Ordner `data/`
(änderbar über die Umgebungsvariable `DATA_DIR`).

## Tests

```bash
.venv/bin/pytest
```

## Aufbau

- `app/main.py` – Routen (FastAPI)
- `app/models.py` – Datenmodell: Modell, Datei, Tag
- `app/storage.py` – Dateiablage unter `data/files/<modell-id>/`, Tag-Hilfen
- `app/templates/`, `app/static/` – Oberfläche
