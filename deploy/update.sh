#!/usr/bin/env bash
# Vom Update-Button der Seite gestartet (3d-druckvorlagen-update.service), läuft als root.
# Holt das aktuelle install.sh und führt es aus, wie der Update-Befehl von Hand.
set -euo pipefail

# In einer Funktion, damit bash alles gelesen hat, bevor das Update diese Datei ersetzt
main() {
  local app_dir="${APP_DIR:-/opt/3d-druckvorlagen}"
  local request="${REQUEST_FILE:-/var/lib/3d-druckvorlagen/update-anfordern}"
  # Nicht im Datenverzeichnis: dort dürfte die Web-App einen Link unterschieben, dem root beim Schreiben folgt
  local log_file="${LOG_FILE:-/var/log/3d-druckvorlagen-update.log}"
  umask 022
  exec > "${log_file}" 2>&1
  trap 'echo "== Beendet: $?"' EXIT
  rm -f "${request}"
  echo "Update gestartet"
  git -C "${app_dir}" fetch --quiet origin main
  bash -c "$(git -C "${app_dir}" show origin/main:deploy/install.sh)"
}

main
exit
