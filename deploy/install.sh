#!/usr/bin/env bash
# Installiert oder aktualisiert die 3D-Druckvorlagen-App in einem Debian-LXC (Proxmox).
# Aufruf als root im Container:
#   bash -c "$(wget -qO- https://raw.githubusercontent.com/beyerste/3D/main/deploy/install.sh)"
# Erneut ausführen = Update (Code holen, Abhängigkeiten aktualisieren, Dienst neu starten).
set -euo pipefail

APP_NAME="3d-druckvorlagen"
REPO_URL="${REPO_URL:-https://github.com/beyerste/3D.git}"
CHANNEL="${CHANNEL:-}"  # main oder version (letzte veröffentlichte); leer = Auswahl auf der Update-Seite
[[ -n "${BRANCH:-}" ]] && CHANNEL="main"  # ein ausdrücklich gewählter Zweig geht vor
BRANCH="${BRANCH:-main}"
APP_DIR="${APP_DIR:-/opt/${APP_NAME}}"
DATA_DIR="${DATA_DIR:-/var/lib/${APP_NAME}}"
ENV_FILE="/etc/${APP_NAME}.env"
SERVICE_FILE="/etc/systemd/system/${APP_NAME}.service"
APP_USER="druck3d"
PORT="${PORT:-8000}"
ORCA_DIR="/opt/orcaslicer"
INSTALL_ORCA="${INSTALL_ORCA:-1}"  # INSTALL_ORCA=0: ohne OrcaSlicer (keine automatische Filamentmenge)

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }

if [[ $EUID -ne 0 ]]; then
  echo "Bitte als root ausführen." >&2
  exit 1
fi

# Auswahl der Update-Seite lesen; ohne Auswahl wie bisher der Zweig
read_channel() {
  local dir=""
  [[ -f "${ENV_FILE}" ]] && dir="$(sed -n 's/^DATA_DIR=//p' "${ENV_FILE}" | tail -n 1)"
  if [[ "$(cat "${dir:-${DATA_DIR}}/update-kanal" 2>/dev/null)" == "version" ]]; then echo version; else echo main; fi
}

# Stand, der installiert werden soll. Nie auf eine ältere Version zurück: die Datenbank ist schon weiter.
choose_target() {
  local tag=""
  if [[ "${CHANNEL}" == "version" ]]; then
    tag="$(git -C "${APP_DIR}" for-each-ref --count=1 --sort=-v:refname --merged "origin/${BRANCH}" --format='%(refname:short)' 'refs/tags/v[0-9]*')"
  fi
  if [[ -z "${tag}" ]]; then
    echo "origin/${BRANCH}"
  elif [[ -n "${OLD_REV}" ]] && git -C "${APP_DIR}" merge-base --is-ancestor "${tag}" HEAD; then
    echo HEAD
  else
    echo "${tag}"
  fi
}

CHANNEL="${CHANNEL:-$(read_channel)}"

log "Pakete installieren"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv git ca-certificates >/dev/null

log "Benutzer ${APP_USER} anlegen"
if ! id "${APP_USER}" >/dev/null 2>&1; then
  useradd --system --home-dir "${DATA_DIR}" --no-create-home --shell /usr/sbin/nologin "${APP_USER}"
fi

log "Code nach ${APP_DIR} holen ($([[ "${CHANNEL}" == "version" ]] && echo "letzte Version" || echo "${BRANCH}"))"
OLD_REV=""
if [[ -d "${APP_DIR}/.git" ]]; then
  OLD_REV="$(git -C "${APP_DIR}" rev-parse --short HEAD 2>/dev/null || true)"
  git -C "${APP_DIR}" fetch --quiet --tags origin "${BRANCH}"
else
  git clone --quiet --branch "${BRANCH}" "${REPO_URL}" "${APP_DIR}"
fi
TARGET="$(choose_target)"
git -C "${APP_DIR}" reset --quiet --hard "${TARGET}"
if [[ "${TARGET}" == "HEAD" ]]; then
  echo "  Die letzte Version ist schon enthalten, der Code bleibt unverändert."
fi

log "Python-Umgebung einrichten"
if [[ ! -x "${APP_DIR}/.venv/bin/python" ]]; then
  python3 -m venv "${APP_DIR}/.venv"
fi
"${APP_DIR}/.venv/bin/pip" install --quiet --upgrade pip
"${APP_DIR}/.venv/bin/pip" install --quiet -r "${APP_DIR}/requirements.txt"

log "Datenverzeichnis ${DATA_DIR}"
mkdir -p "${DATA_DIR}/files"
# Nicht rekursiv über alles: ein Proxmox-Mountpoint enthält "lost+found", das dem Host gehört.
chown "${APP_USER}:${APP_USER}" "${DATA_DIR}"
chmod 750 "${DATA_DIR}"
chown -R "${APP_USER}:${APP_USER}" "${DATA_DIR}/files"
chmod 750 "${DATA_DIR}/files"
for f in "${DATA_DIR}"/db.sqlite3*; do
  [[ -e "$f" ]] && chown "${APP_USER}:${APP_USER}" "$f"
done

NEW_PASSWORD=""
if [[ ! -f "${ENV_FILE}" ]]; then
  log "Konfiguration ${ENV_FILE} anlegen"
  NEW_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(12))')"
  umask 077
  cat > "${ENV_FILE}" <<CONF
# Konfiguration der 3D-Druckvorlagen-App. Nach Änderungen: systemctl restart ${APP_NAME}
DATA_DIR=${DATA_DIR}
PORT=${PORT}
# Erster Admin-Zugang (wird nur übernommen, solange es noch keine Benutzer gibt).
# Weitere Benutzer und Passwortänderungen danach auf der Seite unter "Benutzer" bzw. "Mein Konto".
APP_USER=admin
APP_PASSWORD=${NEW_PASSWORD}
CONF
  umask 022
  chown root:"${APP_USER}" "${ENV_FILE}"
  chmod 640 "${ENV_FILE}"
fi

# OrcaSlicer berechnet die Filamentmenge der Modelle. Die Seite läuft auch ohne; deshalb bricht hier nichts ab.
# Das Flathub-Paket wird nur ausgepackt und ohne Flatpak-Sandbox gestartet, denn die braucht Rechte,
# die ein unprivilegierter LXC-Container nicht hat. Neu installieren: ${ORCA_DIR} löschen, Skript erneut starten.
install_orca() {
  local free app runtime loader
  if [[ "$(uname -m)" != "x86_64" ]]; then
    echo "  übersprungen: OrcaSlicer gibt es hier nur für x86_64"
    return 1
  fi
  free="$(df --output=avail -BM /opt | tail -1 | tr -dc '0-9')"
  if (( free < 3500 )); then
    echo "  übersprungen: ${free} MB frei, nötig sind 3500 MB. Disk vergrößern und Skript erneut starten."
    return 1
  fi
  apt-get install -y -qq --no-install-recommends flatpak patchelf >/dev/null || return 1
  rm -rf "${ORCA_DIR}"
  mkdir -p "${ORCA_DIR}/flatpak"
  export FLATPAK_USER_DIR="${ORCA_DIR}/flatpak" FLATPAK_BWRAP=/bin/false
  flatpak --user remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo || return 1
  flatpak --user install -y --noninteractive --no-related flathub com.orcaslicer.OrcaSlicer || return 1
  app="$(readlink -f "${ORCA_DIR}/flatpak/app/com.orcaslicer.OrcaSlicer/current/active/files")"
  runtime="$(readlink -f "${ORCA_DIR}"/flatpak/runtime/org.gnome.Platform/x86_64/*/active/files)"
  loader="${runtime}/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"
  [[ -x "${app}/bin/orca-slicer" && -e "${loader}" ]] || return 1
  patchelf --set-interpreter "${loader}" --output "${app}/bin/orca-cli" "${app}/bin/orca-slicer" || return 1
  chmod 755 "${app}/bin/orca-cli"
  cat > "${ORCA_DIR}/orca-slicer" <<WRAPPER
#!/bin/sh
export LANG=C.UTF-8 LC_NUMERIC=C
export LD_LIBRARY_PATH="${app}/lib:${app}/lib64:${runtime}/lib/x86_64-linux-gnu:${runtime}/lib:${runtime}/lib/x86_64-linux-gnu/pulseaudio"
exec "${app}/bin/orca-cli" "\$@"
WRAPPER
  chmod 755 "${ORCA_DIR}/orca-slicer"
  if ! runuser -u "${APP_USER}" -- env -i PATH=/usr/bin:/bin "${ORCA_DIR}/orca-slicer" --help >/dev/null 2>&1; then
    echo "  OrcaSlicer startet hier nicht"
    return 1
  fi
}

if [[ "${INSTALL_ORCA}" == "1" && ! -x "${ORCA_DIR}/orca-slicer" ]]; then
  log "OrcaSlicer für die Filamentmenge installieren (rund 1,6 GB, dauert einige Minuten)"
  if ! install_orca; then
    rm -rf "${ORCA_DIR}"
    echo "  Ohne OrcaSlicer wird die Filamentmenge nicht automatisch berechnet, alles andere läuft normal."
  fi
fi
ORCA_NOTE=""
if [[ -x "${ORCA_DIR}/orca-slicer" ]]; then
  MEM_MB="$(awk '/^MemTotal:/ {print int($2 / 1024)}' /proc/meminfo)"
  if (( MEM_MB < 3500 )); then
    ORCA_NOTE="Der Container hat ${MEM_MB} MB RAM. Für die Filamentmenge großer Modelle sind 4096 MB empfohlen."
  fi
fi

log "systemd-Dienst einrichten"
install -m 644 "${APP_DIR}/deploy/${APP_NAME}.service" "${SERVICE_FILE}"
# Update-Button der Seite; fehlt in älteren Versionen
UPDATE_UNIT="${APP_NAME}-update"
if [[ -f "${APP_DIR}/deploy/${UPDATE_UNIT}.path" ]]; then
  install -m 644 "${APP_DIR}/deploy/${UPDATE_UNIT}.service" "${APP_DIR}/deploy/${UPDATE_UNIT}.path" /etc/systemd/system/
  rm -f "${DATA_DIR}/update-anfordern"
fi
systemctl daemon-reload
if [[ -f "${APP_DIR}/deploy/${UPDATE_UNIT}.path" ]]; then
  systemctl enable --quiet "${UPDATE_UNIT}.path"
  systemctl restart "${UPDATE_UNIT}.path"
fi
systemctl enable --quiet "${APP_NAME}"
systemctl restart "${APP_NAME}"

sleep 2
PORT_NOW="$(grep -E '^PORT=' "${ENV_FILE}" | cut -d= -f2)"
IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
if systemctl is-active --quiet "${APP_NAME}"; then
  log "Fertig: http://${IP:-<ip>}:${PORT_NOW:-8000}"
else
  echo "Dienst läuft nicht. Details: journalctl -u ${APP_NAME} -n 50" >&2
  exit 1
fi
# Installierten Stand anzeigen: letzter Merge (Commit) auf ${BRANCH}
NEW_REV="$(git -C "${APP_DIR}" rev-parse --short HEAD)"
echo
echo "  Version:             $(sed -n 's/^__version__ = "\(.*\)".*/\1/p' "${APP_DIR}/app/__init__.py")"
echo "  Installierter Stand: $(git -C "${APP_DIR}" log -1 --date=format:'%d.%m.%Y %H:%M' --format='%h vom %cd')"
echo "  Letzter Merge:       $(git -C "${APP_DIR}" log -1 --format='%s')"
if [[ -n "${OLD_REV}" && "${OLD_REV}" != "${NEW_REV}" ]]; then
  echo "  Neu seit ${OLD_REV}:"
  git -C "${APP_DIR}" log -n 20 --format='    - %s' "${OLD_REV}..${NEW_REV}"
elif [[ -n "${OLD_REV}" ]]; then
  echo "  (keine Änderungen seit dem letzten Update)"
fi
if [[ -n "${ORCA_NOTE}" ]]; then
  echo
  echo "  Hinweis: ${ORCA_NOTE}"
fi
if [[ -n "${NEW_PASSWORD}" ]]; then
  echo
  echo "  Benutzer: admin"
  echo "  Passwort: ${NEW_PASSWORD}"
  echo "  (steht auch in ${ENV_FILE}; nach der Anmeldung unter \"Mein Konto\" änderbar)"
fi
