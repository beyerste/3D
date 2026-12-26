# Changelog

## [1.3.0](https://github.com/beyerste/3D/compare/v1.2.0...v1.3.0) (2026-12-26)


### Neue Funktionen

* Drucker mit Druckaufträgen und Spulen im Filamentwechsler ([#54](https://github.com/beyerste/3D/issues/54)) ([fd7fa3e](https://github.com/beyerste/3D/commit/fd7fa3e73bf4a6c46c616d7dd237cd1d42ee19b9))
* Fehler und Warteschlange als Zahl neben „Slicing“ anzeigen ([#56](https://github.com/beyerste/3D/issues/56)) ([5d9743c](https://github.com/beyerste/3D/commit/5d9743c2d3bc8d0f78fc56fe2a386e252599d954))
* Filament beim Klick auf „Gedruckt“ von den passenden Spulen abziehen ([#53](https://github.com/beyerste/3D/issues/53)) ([d20a857](https://github.com/beyerste/3D/commit/d20a8579443821e13be11826d936c60215fa0266))
* Filamentkacheln übersichtlicher und nach Material, Farbe und Füllmenge sortiert ([#49](https://github.com/beyerste/3D/issues/49)) ([977ffa1](https://github.com/beyerste/3D/commit/977ffa1f09c9f18dd19ab27d3eb74cd12e0d139e))
* Filamentlager nach Material, Farbe und „fast leer“ filtern ([#48](https://github.com/beyerste/3D/issues/48)) ([123296a](https://github.com/beyerste/3D/commit/123296afba53e44b5c4199b36d71466495f047f8))
* Filamentmenge automatisch mit OrcaSlicer berechnen ([#45](https://github.com/beyerste/3D/issues/45)) ([7c452e2](https://github.com/beyerste/3D/commit/7c452e2cd9dbf5ec4272fc1cee0904cbe441a01b))
* Filamentmenge je Filament und Einzelteil, Materialkosten und „Jetzt slicen“ ([#50](https://github.com/beyerste/3D/issues/50)) ([c99bdf2](https://github.com/beyerste/3D/commit/c99bdf2e353949cc8bc557d42547c6240f9a4231))
* Filamentspulen einem Producer zuordnen ([#61](https://github.com/beyerste/3D/issues/61)) ([405fe08](https://github.com/beyerste/3D/commit/405fe080a7e56898d0b7d938d834821be21459da))
* Producer-Rolle, Druckaufträge an einen Producer, Filament im Auftrag änderbar ([#60](https://github.com/beyerste/3D/issues/60)) ([aa14f90](https://github.com/beyerste/3D/commit/aa14f9076e9310155f6132aec752b00db1c911c3))
* Seite „Slicing“ mit Fortschritt und „Alle neu slicen“ ([#51](https://github.com/beyerste/3D/issues/51)) ([2e9b198](https://github.com/beyerste/3D/commit/2e9b198d5d7213f21bb0122572dd8f88171b8bfb))
* Zahl der offenen Druckaufträge im Menü anzeigen ([#55](https://github.com/beyerste/3D/issues/55)) ([c0f10d6](https://github.com/beyerste/3D/commit/c0f10d6b596690ff0178daeb1e5365121ef049f4))


### Fehlerbehebungen

* Ins Druckbett ragende Teile richtig slicen ([#58](https://github.com/beyerste/3D/issues/58)) ([232319c](https://github.com/beyerste/3D/commit/232319c2088579413b253cbad33da20b08e41c98))
* Mehr 3MF-Dateien slicen, Limit je Datei auf 45 Minuten ([#57](https://github.com/beyerste/3D/issues/57)) ([c88d955](https://github.com/beyerste/3D/commit/c88d9559ce46b86138980b02c69f905d84d04654))
* Quelle, Lizenz und Filament lassen sich wieder leeren ([#47](https://github.com/beyerste/3D/issues/47)) ([290a97b](https://github.com/beyerste/3D/commit/290a97b604afbea9e7ef1e9a504e06370a80ec6a))
* Slicing bleibt nicht mehr an einzelnen Dateien hängen ([#52](https://github.com/beyerste/3D/issues/52)) ([f6171a8](https://github.com/beyerste/3D/commit/f6171a84dc209747782e0c5f0fb8f079180fb759))
* Teile mit zu wenig Auflage sicher mit Stützen rechnen ([#59](https://github.com/beyerste/3D/issues/59)) ([9a4df47](https://github.com/beyerste/3D/commit/9a4df47a10db7d87d45bf1e5c2c849dc4c2ede46))

## [1.2.0](https://github.com/beyerste/3D/compare/v1.1.0...v1.2.0) (2026-12-22)


### Neue Funktionen

* Alle Dateien eines Modells als ZIP herunterladen ([#42](https://github.com/beyerste/3D/issues/42)) ([ea7d190](https://github.com/beyerste/3D/commit/ea7d190a163a95188f0449d3d9ea34b038e1b7c6))
* Bearbeiten und Löschen nur für Ersteller und Admins ([#32](https://github.com/beyerste/3D/issues/32)) ([49bbb6e](https://github.com/beyerste/3D/commit/49bbb6ef61001d018862154162c1ebb87379dc5c))
* Button „In Bambu Studio öffnen“ für 3MF-Dateien ([#31](https://github.com/beyerste/3D/issues/31)) ([00732b4](https://github.com/beyerste/3D/commit/00732b446b4cbfb92aa15f53b878d95e57f3a5ea))
* Druckprotokoll mit Datum, Ergebnis, Filament, Notiz und Foto ([#36](https://github.com/beyerste/3D/issues/36)) ([6842734](https://github.com/beyerste/3D/commit/6842734fb05de9e9e766164d9bb4d68ef597a088))
* Druckzeit und Filamentverbrauch aus gesliceten 3MF-Dateien anzeigen ([#40](https://github.com/beyerste/3D/issues/40)) ([d8b862c](https://github.com/beyerste/3D/commit/d8b862c6191e612f9c993f26a2562f1bbe365baf))
* Favoriten und weitere Sortierungen in der Übersicht ([#41](https://github.com/beyerste/3D/issues/41)) ([a53d3f7](https://github.com/beyerste/3D/commit/a53d3f7bd75735784becd28cc3474125039295f6))
* Filament- und Tag-Filter als linke Seitenleiste ([#30](https://github.com/beyerste/3D/issues/30)) ([c0fb7d5](https://github.com/beyerste/3D/commit/c0fb7d59ea9f9dd823c4292e6485ea87c8ad0273))
* Filamentlager mit Markierung „original verpackt“ und Spule als Vorlage ([#44](https://github.com/beyerste/3D/issues/44)) ([5cd20a2](https://github.com/beyerste/3D/commit/5cd20a29b43a0a29339a26c53122e47a295f2492))
* Filamentlager mit Spulen und automatischem Verbrauch ([#43](https://github.com/beyerste/3D/issues/43)) ([4f0f512](https://github.com/beyerste/3D/commit/4f0f512ac5d6c61b711a44a769521261d6481634))
* Filamenttyp als eigenes Feld statt Tag, mit Filter ([#28](https://github.com/beyerste/3D/issues/28)) ([46523fc](https://github.com/beyerste/3D/commit/46523fc508d7b4762795abca76ad8d6dc6b915dd))
* Kacheln ohne Vorschaubild nach dem Erzeugen anzeigen ([#35](https://github.com/beyerste/3D/issues/35)) ([0467461](https://github.com/beyerste/3D/commit/046746189278921b918f545a6556f22293f0dda1))
* Kacheln zeigen „Sammlung“ statt Dateianzahl ([#33](https://github.com/beyerste/3D/issues/33)) ([7215830](https://github.com/beyerste/3D/commit/7215830f6ec9065acccb7d8b623562d3d8737aeb))
* Papierkorb, gelöschte Modelle 30 Tage wiederherstellbar ([#38](https://github.com/beyerste/3D/issues/38)) ([3a6e91c](https://github.com/beyerste/3D/commit/3a6e91c140f1ab00e03b7fc7a28a2df398dd28fd))
* Quelle und Lizenz pro Modell ([#39](https://github.com/beyerste/3D/issues/39)) ([b4b4f6e](https://github.com/beyerste/3D/commit/b4b4f6efebce9568e227da257d70292229fd092b))
* Status mit einem Klick auf der Detailseite setzen ([#37](https://github.com/beyerste/3D/issues/37)) ([85988ee](https://github.com/beyerste/3D/commit/85988ee4a9e00be908a5f425cf64f43e8c16191a))
* Vorschaubild selbst auswählen ([#34](https://github.com/beyerste/3D/issues/34)) ([ca8b32c](https://github.com/beyerste/3D/commit/ca8b32ce5bc430391a8076582df4e4a31780002b))

## [1.1.0](https://github.com/beyerste/3D/compare/v1.0.0...v1.1.0) (2026-12-20)


### Neue Funktionen

* Titel, Beschreibung, Filamenttyp und Bilder aus 3MF übernehmen ([#24](https://github.com/beyerste/3D/issues/24)) ([3cb5de0](https://github.com/beyerste/3D/commit/3cb5de0327336e611ff64465eb0d95006b57cc0f))
* Vorschaubilder als Overlay zum Durchblättern ([#26](https://github.com/beyerste/3D/issues/26)) ([7f4c827](https://github.com/beyerste/3D/commit/7f4c82760cad26828437f94ea0b259b950670934))

## 1.0.0 (2026-12-20)

Erster versionierter Stand: Verwaltung von 3MF/STL-Dateien mit Tags, Titel und Beschreibung, Ordner-Import, 3D-Vorschau mit Farben und Druckplatten, Suche und Filter, Benutzerverwaltung, private Modelle und Installationsskript für Debian-LXC.
