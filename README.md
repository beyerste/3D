# 3D-Druckvorlagen

Private Web-App zum Ablegen und Wiederfinden von 3D-Druckdateien (STL, 3MF, …) mit Titel, Beschreibung, Tags und Status.

## Stand

- [x] Schritt 1: Grundgerüst (Hochladen, Übersicht, Detailseite, Download, Tags, Status)
- [x] Schritt 2: Ordner-Import (Ordner → Tags, Bündel-Ordner, Status „zu drucken“)
- [x] Schritt 3: 3D-Vorschau (STL, 3MF, OBJ) und Vorschaubilder
- [x] Schritt 4: Suche und Tag-Filter, Bearbeiten/Löschen, Passwortschutz, Installation als LXC-Container auf Proxmox

## Installation auf Proxmox (LXC)

1. In Proxmox einen Container anlegen: Vorlage **Debian 12** (oder 13), 2 CPU-Kerne, 4 GB RAM,
   12 GB Disk (ohne automatische Filamentmenge reichen 1 Kern, 1 GB RAM und 8 GB Disk). Netzwerk per DHCP oder feste IP. „Unprivilegiert“ ist in Ordnung.
2. Empfohlen: eine eigene Disk bzw. einen **Mountpoint** für die Daten anlegen und im Container unter
   `/var/lib/3d-druckvorlagen` einhängen (Ressourcen → Hinzufügen → Mountpoint). Dann lassen sich die Modelle
   getrennt sichern und der Container jederzeit neu aufsetzen.
3. Container starten, Konsole öffnen und als root ausführen:

   ```bash
   apt-get update && apt-get install -y wget
   bash -c "$(wget -qO- https://raw.githubusercontent.com/beyerste/3D/main/deploy/install.sh)"
   ```

   Am Ende stehen die Adresse (`http://<ip>:8000`) und das erzeugte Passwort (Benutzer `admin`).
   Mit diesem Zugang anmelden, danach lässt sich das Passwort unter „Mein Konto“ (Klick auf den Namen oben) ändern.

**Update:** denselben Befehl erneut ausführen. Daten und Passwort bleiben erhalten.

Gibt es auf GitHub etwas Neues, sehen Admins oben den Punkt **Update** mit allen Änderungen seit dem installierten
Stand. Dort lässt sich wählen, woher Updates kommen: vom Zweig `main` (Standard, jede Änderung sofort) oder nur die
letzte veröffentlichte Version. Der Update-Befehl richtet sich nach dieser Auswahl und bleibt derselbe; einmalig anders
geht es mit `CHANNEL=main` oder `CHANNEL=version` davor. Auf eine ältere Version geht er nie zurück: Wer schon neuer
ist, bleibt auf seinem Stand, bis die nächste Version erscheint. Die Seite fragt dafür alle 6 Stunden die
GitHub-API ab; `UPDATE_CHECK=0` schaltet das ab. Von Hand prüfen geht über die Versionsnummer unten auf der Seite.

„Jetzt aktualisieren“ auf dieser Seite startet das Update direkt auf dem Server und zeigt die Ausgabe. Die Web-App hat
dafür keine Root-Rechte: Sie legt nur die Datei `update-anfordern` im Datenverzeichnis an, worauf systemd
(`3d-druckvorlagen-update.path`) das aktuelle `install.sh` als root ausführt. Das Protokoll steht in
`/var/log/3d-druckvorlagen-update.log`. Abschalten: `systemctl disable --now 3d-druckvorlagen-update.path` (das nächste
Update schaltet es wieder ein).

**Einstellungen** in `/etc/3d-druckvorlagen.env` (danach `systemctl restart 3d-druckvorlagen`):
`PORT`, `APP_USER`, `APP_PASSWORD`, `UPDATE_CHECK`. `APP_USER`/`APP_PASSWORD` werden nur beim ersten Start als Admin-Zugang
übernommen, solange es noch keine Benutzer gibt. Danach werden Benutzer auf der Seite verwaltet.

## Benutzer

Die Seite verlangt eine Anmeldung, sobald es mindestens einen Benutzer gibt (Anmeldung bleibt 30 Tage
gespeichert). Admins sehen oben den Punkt **Benutzer**: dort neue Benutzer anlegen, Passwörter neu
setzen, Rollen vergeben und Benutzer löschen. Jeder Benutzer kann unter „Mein Konto“ sein Passwort
und seinen Anzeigenamen ändern. Der Anzeigename steht auf den Seiten statt des Anmeldenamens; zum Anmelden
gilt weiter der Anmeldename. Ist kein Anzeigename gesetzt, erscheint der Anmeldename.
Ebenfalls unter „Mein Konto“ lässt sich ein Profilbild hochladen und der Ausschnitt wählen. Es steht oben in der Leiste und
neben dem Namen bei Vorlagen, Drucken, Druckern, Aufträgen und Spulen; ohne Bild zeigen Leiste, Konto und Benutzerliste
die Anfangsbuchstaben. Admins können Profilbilder entfernen.
Wer seine privaten Vorlagen nicht in der Übersicht sehen möchte, blendet sie dort für sich aus („Private Vorlagen
anzeigen“). Die Übersicht nennt dann nur ihre Anzahl. Druckprotokoll, Aufträge und Papierkorb zeigen sie weiterhin.
Producer und Admins haben zusätzlich einen Producernamen, der bei Druckaufträgen steht (leer = Anzeigename). Beide
Namen dürfen doppelt vorkommen; beim Producernamen weist die Seite beim Speichern darauf hin, und in Auswahllisten
steht dann der Anmeldename dahinter. Alle Benutzer dürfen Modelle hochladen und herunterladen. Bearbeiten und löschen darf ein Modell
nur, wer es hinzugefügt hat, und Admins. Modelle aus der Zeit vor dieser Regel (ohne bekannten Ersteller)
können nur Admins ändern. Tags umbenennen und löschen dürfen nur Admins.

| Rolle | darf |
| --- | --- |
| Benutzer | Vorlagen hochladen, Drucke eintragen, Druckaufträge erteilen |
| Producer | zusätzlich eigene Drucker und Spulen verwalten; bekommt Druckaufträge zugewiesen, plant und erledigt sie |
| Admin | wie Producer, dazu Benutzer, fremde Drucker, Spulen und Modelle verwalten |

Wird ein Producer gelöscht oder wieder zum Benutzer, gehen seine Drucker, Spulen und Aufträge an den Admin, der das macht.

**Admin-Passwort vergessen?** Im Container:

```bash
cd /opt/3d-druckvorlagen
runuser -u druck3d -- sh -c 'set -a; . /etc/3d-druckvorlagen.env; .venv/bin/python -m app.benutzer passwort admin'
```

(`... app.benutzer liste` zeigt alle Benutzer, `... app.benutzer admin <name>` legt einen Admin an.)

**Logs:** `journalctl -u 3d-druckvorlagen -f`

**Backup:** Alles liegt in `/var/lib/3d-druckvorlagen` (Datenbank `db.sqlite3` und Ordner `files/`).
Proxmox-Backups des Containers (inkl. Mountpoint, falls „Backup“ angehakt) sichern also alles.

Die Anmeldung ist für das Heimnetz gedacht. Soll die Seite von außen erreichbar sein, bitte
einen Reverse-Proxy mit HTTPS davorschalten (z. B. Nginx Proxy Manager oder Caddy).

## Lokal starten

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --reload
```

Dann http://localhost:8000 öffnen. Ohne Benutzer ist die Seite offen; mit `APP_PASSWORD=geheim` wird beim Start der Admin `admin` angelegt
(oder den ersten Benutzer unter „Benutzer“ anlegen). Datenbank (SQLite) und Dateien landen im Ordner `data/`
(änderbar über die Umgebungsvariable `DATA_DIR`).

## Filamentmenge

Die Seite berechnet für jede 3MF- und STL-Datei im Hintergrund, wie viel Filament sie braucht. Dafür installiert
`install.sh` [OrcaSlicer](https://www.orcaslicer.com) nach `/opt/orcaslicer` (rund 1,6 GB; nötig sind 3,5 GB freier Platz).

- 3MF: mit den gespeicherten Druckeinstellungen (Füllung, Wände, Schichthöhe, Stützen …), alle druckbaren Teile zusammen.
- STL: mit 15 % Füllung, 2 Wänden, 0,2 mm Schichthöhe und dem Filament, das beim Modell eingetragen ist (sonst PLA).
- Bereits geslicte 3MF-Dateien behalten den Wert aus dem Slicer.
- Der Wert ist eine Schätzung ohne Spülabfall beim Farbwechsel. Unter „Bearbeiten“ lässt sich ein eigener eintragen.
- Dazu zeigt die Modellseite die Menge je Filament und Einzelteil und das Stützmaterial. Steht bei den Spulen im
  Filamentlager ein Kilopreis, kommen die Materialkosten dazu (Mittelwert der Spulen gleichen Materials).
- „Jetzt slicen“ berechnet ein Modell neu und zieht es in der Warteschlange nach vorn.
- Admins sehen unter „Slicing“ den Fortschritt und können alle oder nur die fehlgeschlagenen Dateien neu slicen.
  Die Zahl daneben im Menü ist rot bei nicht berechenbaren Dateien, sonst gelb, solange noch Dateien warten.
  Bei Fehlern trägt auch der Menüknopf einen roten Punkt.
- Große Modelle brauchen gut 2 GB RAM. Reicht der Speicher nicht, steht das beim Modell; die Seite läuft weiter.

Ohne OrcaSlicer installieren: `INSTALL_ORCA=0` vor den Installationsbefehl setzen.

## Ordner importieren

Nur für Admins: Unter „Ordner importieren“ einen ganzen Modell-Ordner auswählen (z. B. aus der iCloud). Die Seite zeigt
vorher, welche Modelle mit welchen Tags entstehen:

- Jede 3D-Datei wird ein Modell; gleichnamige Dateien (`teil.3mf`, `teil.stl`, `teil.jpg`) werden zusammengefasst.
- Ordnernamen werden zu Tags. Ordner mit „zu drucken“ im Namen setzen den Status „zu drucken“.
- Thingiverse-Downloads (Ordner mit `files/`) und Printables-Downloads (`…_files`) werden automatisch
  ein Modell; weitere Ordner lassen sich per Haken zu einem Modell zusammenfassen.
- Ordner umbenennen: `Alt = Neu` (oder `Alt =` für „kein Tag“).
- Bereits importierte Dateien werden beim erneuten Import übersprungen: zuerst über den Pfad, dann über
  den Inhalt (SHA-256). Verschobene oder umbenannte Dateien werden so ebenfalls erkannt.
- Die Detailseite weist darauf hin, wenn es eine Datei mit gleichem Inhalt in einem anderen Modell gibt.

Regeln im Detail: `app/importer.py`.

## 3D-Vorschau und Vorschaubilder

- Die Detailseite zeigt STL-, 3MF- und OBJ-Dateien drehbar an (three.js, lokal unter `app/static/vendor/three`).
- Vorschaubilder in der Übersicht: Foto aus den Dateien, sonst das in 3MF-Dateien eingebettete
  Plattenbild (Bambu Studio, OrcaSlicer, PrusaSlicer), sonst ein vom Browser gerendertes Bild.
- „ohne Vorschaubild – jetzt erzeugen“ in der Übersicht rendert alle fehlenden Bilder auf einmal.
- Vorschaubild selbst wählen (Detailseite): „Als Vorschaubild“ unter einem Bild der Galerie oder in der
  3D-Ansicht „Ansicht als Vorschaubild“. „Vorschaubild wieder automatisch wählen“ macht das rückgängig.

## Quelle und Lizenz

Beim Hochladen und Bearbeiten lassen sich ein Link zur Quelle und die Lizenz angeben. Die Lizenz kommt, wenn vorhanden,
automatisch aus der 3MF. Importierte Thingiverse-Ordner („Name - 1234567“) werden mit ihrer Seite verlinkt, auch
nachträglich für den Bestand. Lizenzen für den Bestand ergänzt „Ordner importieren“ → „Aus 3MF-Dateien ergänzen“.

## Druckzeit und Filamentverbrauch

Die Detailseite zeigt Druckzeit und Filamentverbrauch je Druckplatte, wenn sie in der 3MF stehen. Das ist nur der
Fall, wenn das Projekt in Bambu Studio oder OrcaSlicer erst gesliced und danach gespeichert wurde.

## Filamentlager

- Unter „Filament“ (oben) stehen die Spulen mit Material, Hersteller, Farbe und Restmenge.
- Jede Spule gehört dem Producer, der sie angelegt hat. Sehen können alle das ganze Lager, ändern nur der Besitzer und
  Admins. Admins können Spulen unter „Bearbeiten“ übergeben und beim Anlegen gleich zuordnen.
- Producer tragen Drucke mit ihren eigenen Spulen ein. Benutzer haben keine eigenen und wählen aus allen; gehören die
  verschiedenen Producern, fragt „Gedruckt“ immer nach.
- Sortiert ist nach Material, Farbe und Füllmenge: offene Spulen vor original verpackten, die mit dem wenigsten Rest zuerst.
- Links lässt sich das Lager nach Producer (ab zwei), Material, Farbe und „Fast leer“ (unter 100 g) filtern, auch kombiniert. Die Farbe wird
  aus dem Farbfeld der Spule einem Grundton zugeordnet (z. B. Rot, Blau, Beige), nicht aus dem Farbnamen.
- Beim Eintragen eines Drucks eine oder mehrere Spulen mit Gramm angeben, der Verbrauch geht dann von der Restmenge ab.
  Steht der Verbrauch in einer gesliceten 3MF mit einer Platte, ist er schon vorausgefüllt.
- „Gedruckt“ zieht die berechnete Menge von selbst ab: von der Spule mit gleichem Material und gleicher Farbe (sonst
  gleichem Grundton), offene zuerst, dann die mit dem wenigsten Rest, der noch reicht. „PLA“ passt dabei auch zu
  „PLA MATTE“ und „PLA+“, nicht zu „PLA-CF“. Fehlt die Farbe, passen mehrere ähnliche, reicht der Rest nicht, ist die
  Menge unbekannt oder hat das Modell mehrere Teile, fragt eine eigene Seite nach. Ohne Spulen im Lager entfällt das.
- Wird der Status unter „Bearbeiten“ auf „gedruckt“ gesetzt, kommt immer die Nachfrage. Die Mehrfachauswahl in der
  Übersicht ändert nur den Status.
- Wird ein Eintrag im Druckprotokoll gelöscht, kommt sein Verbrauch zurück auf die Spule. Beim endgültigen Löschen
  eines ganzen Modells bleibt das Filament verbraucht.
- Neue Spulen lassen sich als „original verpackt“ markieren. Die Markierung endet mit dem ersten eingetragenen Druck.
- „Als Vorlage“ legt eine neue, volle Spule mit den Werten einer vorhandenen an, auch von einer leeren.
- „Noch drauf“ lässt sich jederzeit von Hand korrigieren, z. B. nach dem Wiegen.

## Drucker und Druckaufträge

- Im Menü (☰) unter „Drucker“ legen Producer und Admins Drucker mit Name, Typ und Notiz an. Jeder hat eine eigene Warteschlange.
  Die Zahl neben „Drucker“ im Menü zeigt, wie viele Aufträge insgesamt noch offen sind; sie steht auch am Menüknopf.
- Auf der Seite einer Vorlage „Druckauftrag erstellen“ wählen. Je Filament der Vorlage lässt sich dabei ein anderes
  Material oder eine andere Farbe wünschen, aus dem Lager des Producers oder frei gewählt. Mehrere Vorlagen auf einmal gehen in der
  Übersicht über „Auswählen“ → „Druckauftrag an …“, dann ohne geänderte Filamente.
- Der Auftrag geht nicht an einen Drucker, sondern an den gewählten Producer. Nur er und der Auftraggeber sehen ihn, auch
  Admins sonst nicht. Er steht unter „Drucker“ bei „Neue Aufträge“, bis der Producer ihn auf einem seiner Drucker
  einplant. Zur Auswahl stehen alle Producer und Admins mit eigenem Drucker.
- Vorlagen, die ein Producer hochgeladen hat, lassen sich nur bei ihm beauftragen. Das gilt, solange er Producer ist;
  Vorlagen von Benutzern und Admins gehen an jeden.
- Ein Drucker gehört dem, der ihn angelegt hat. Admins können ihn unter „Bearbeiten“ einem anderen Producer übergeben,
  die eingelegten Spulen gehen mit.
- Jedem Drucker lassen sich die Spulen aus dem Filamentlager zuordnen, die in seinem Filamentwechsler liegen. Eine Spule
  liegt immer nur in einem Drucker und gehört demselben Producer wie er. Beim Auftrag steht dann, welches Filament nicht im Wechsler liegt, und beim Erledigen
  wird zuerst von diesen Spulen abgezogen.
- Aufträge lassen sich mit den Pfeilen umsortieren und unter „Ändern“ auf einen anderen Drucker legen oder entfernen. Wird ein
  Drucker gelöscht, sind seine offenen Aufträge wieder neu.
- „Gedruckt“ am Auftrag trägt den Druck samt Drucker ins Druckprotokoll ein, zieht das gewünschte Filament ab und erledigt
  den Auftrag. Hat eine Vorlage genau einen offenen Auftrag, gilt das auch für „Gedruckt“ auf ihrer Seite.
- Beauftragen darf jeder, einplanen und erledigen nur der zugewiesene Producer. Bis zum Einplanen kann der Auftraggeber
  den Auftrag ändern, einem anderen Producer geben oder zurückziehen.
- Private Vorlagen sieht der Producer nicht. Beauftragen kann man sie deshalb nur bei sich selbst, als Producer oder Admin. Liegt eine Vorlage im Papierkorb, ist ihr Auftrag ausgeblendet.
- Die Seite sendet nichts an den Drucker. Gestartet wird der Druck wie bisher, z. B. über „In Bambu Studio öffnen“.

## Favoriten und Sortierung

Mit dem Stern auf der Kachel oder der Detailseite merkt sich jeder Benutzer seine eigenen Favoriten; links in der
Übersicht lassen sie sich filtern. Sortieren geht nach A–Z, neuesten, Favoriten, zuletzt und am häufigsten gedruckt.

## Alles als ZIP

Bei Modellen mit mehreren Dateien lädt „Alles als ZIP“ auf der Detailseite sämtliche Dateien auf einmal herunter.

## Papierkorb

Gelöschte Modelle liegen 30 Tage im Papierkorb (oben im Menü ☰) und lassen sich dort mit Dateien, Tags und
Druckprotokoll wiederherstellen. Danach werden sie beim nächsten Öffnen der Übersicht endgültig gelöscht.
Beim Ordner-Import zählen Modelle im Papierkorb nicht als vorhanden.

## Druckprotokoll

- „Gedruckt“ auf der Detailseite trägt mit einem Klick einen Druck von heute ein, setzt den Status und zieht das Filament vom Lager ab.
  „Zu drucken“ setzt das Modell auf die Druckliste, ein zweiter Klick nimmt es wieder herunter.
- Auf der Detailseite unter „Drucke“ lässt sich jeder Druck mit Datum, Ergebnis, Filament, Notiz und Foto eintragen.
- Eintragen darf jeder, der das Modell sieht; ändern und löschen nur, wer den Druck eingetragen hat, und Admins.
- Ein gelungener Druck setzt den Status auf „gedruckt“ (sofern man das Modell bearbeiten darf).

## Tags und Zusammenführen

- Tags werden als Chips eingegeben: tippen, Vorschlag mit Enter übernehmen, × entfernt. „Häufig“ zeigt die meistgenutzten Tags.
- Auf der Detailseite lassen sich die Tags direkt über „Tags ändern“ anpassen.
- In der Übersicht „Auswählen“ klicken, Karten anklicken und dann für alle Tags hinzufügen/entfernen, den Status setzen
  oder sie **zu einem Modell zusammenführen** (Dateien, Tags und Beschreibungen wandern in das Modell, dessen Titel du behältst).
- Unter „Tags“ (oben) Tags umbenennen, zusammenführen (auf einen vorhandenen Namen umbenennen) oder löschen.

## Tests

```bash
.venv/bin/pytest
```

GitHub Actions (`.github/workflows/ci.yml`) führt bei jedem Push auf `main` und bei jedem Pull Request die Tests
unter Python 3.11 (Debian 12) und 3.13 (Debian 13) aus und prüft `deploy/install.sh` mit shellcheck sowie die
JavaScript-Dateien auf Syntaxfehler.

## Versionen und Releases

Versionen verwaltet [release-please](https://github.com/googleapis/release-please):

- PR-Titel folgen [Conventional Commits](https://www.conventionalcommits.org/de/), z. B. `feat: Suche nach Material` oder `fix: Absturz beim Import`. Beim Squash-Merge wird der Titel zur Commit-Nachricht; die Prüfung „PR-Titel“ achtet darauf.
- `feat:` erhöht die mittlere Stelle (1.**1**.0), `fix:`/`perf:` die letzte (1.0.**1**), `feat!:` oder `BREAKING CHANGE:` die erste. `docs:`, `chore:`, `ci:`, `test:`, `refactor:` erzeugen kein Release.
- Nach jedem Merge auf `main` hält release-please einen PR „chore: Release x.y.z“ mit `CHANGELOG.md` und neuer Version aktuell. Wird er gemergt, entstehen Tag `vX.Y.Z` und ein GitHub-Release.
- Die Version steht in `app/__init__.py`, unten auf jeder Seite und in der Ausgabe von `install.sh`.

## Aufbau

- `app/main.py` – Routen (FastAPI)
- `app/models.py` – Datenmodell: Modell, Datei, Tag
- `app/updates.py` – Prüfung auf eine neue Version bei GitHub
- `app/importer.py` – Regeln für den Ordner-Import
- `app/thumbnails.py` – Vorschaubilder (3MF auslesen, gerenderte Bilder speichern)
- `app/static/viewer.js` – 3D-Ansicht
- `app/storage.py` – Dateiablage unter `data/files/<modell-id>/`, Tag-Hilfen
- `app/templates/`, `app/static/` – Oberfläche
