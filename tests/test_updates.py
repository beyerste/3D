"""Hinweis für Admins auf eine neue Version bei GitHub."""

import os
import re
import subprocess
import urllib.error
from pathlib import Path

import pytest

from app import updates
from tests.test_rights import clients  # noqa: F401

SHA = "a" * 40


def commit(message, sha="b" * 40, day="2026-12-27T19:01:23Z"):
    return {"sha": sha, "commit": {"message": message, "committer": {"date": day}}}


NEW = [
    commit("feat: Profilbild für Benutzer (#66)\n\nfix: steht nur im Text"),
    commit("chore: Release 1.3.0 (#46)"),
    commit("ci: Prüfung schneller"),
    commit("fix(slicing)!: Maße <b>richtig</b> lesen", sha="c" * 40),
]


@pytest.fixture(autouse=True)
def github(monkeypatch, tmp_path):
    """Antwort von GitHub vorgeben: Liste der neuen Commits oder ein Fehler."""
    answer = {"commits": NEW, "status": "ahead", "error": None, "urls": []}

    def fetch(url):
        answer["urls"].append(url)
        if answer["error"]:
            raise answer["error"]
        if url.endswith("/releases/latest"):
            return {"tag_name": "v1.4.0"}
        page = int(url.rsplit("=", 1)[1])
        part = answer["commits"][(page - 1) * updates.PAGE_SIZE : page * updates.PAGE_SIZE]
        return {"status": answer["status"], "total_commits": len(answer["commits"]), "commits": part}

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(updates, "_fetch", fetch)
    monkeypatch.setattr(updates, "_state", updates.State())
    monkeypatch.setattr(updates, "COMMIT", SHA)
    return answer


def test_changes_since_installed_commit(github):
    found = updates.check().update
    assert github["urls"] == [f"https://api.github.com/repos/beyerste/3D/compare/{SHA}...main?per_page=100&page=1"]
    assert found.available and found.version == "1.3.0" and found.internal == 1
    assert [(title, [c.text for c in changes]) for title, changes in found.sections] == [
        ("Neue Funktionen", ["Profilbild für Benutzer"]),
        ("Fehlerbehebungen", ["Maße <b>richtig</b> lesen"]),
    ]
    assert [c.url for c in found.changes] == [
        "https://github.com/beyerste/3D/commit/" + "c" * 40,
        "https://github.com/beyerste/3D/pull/66",
    ]


def test_many_commits_are_read_completely(github):
    github["commits"] = [commit(f"feat: Nr. {i}") for i in range(250)]
    found = updates.check().update
    assert len(github["urls"]) == 3
    assert [found.changes[0].text, found.changes[-1].text, len(found.changes)] == ["Nr. 249", "Nr. 0", 250]


@pytest.mark.parametrize(
    "commits, available", [([], False), ([commit("docs: README")], False), ([commit("chore: Release 1.3.0")], True)]
)
def test_what_counts_as_new(github, commits, available):
    github["commits"] = commits
    assert updates.check().update.available is available


def test_failed_check_keeps_last_result(github):
    good = updates.check()
    github["error"] = urllib.error.URLError("kein Netz")
    bad = updates.check()
    assert (bad.update, bad.checked_at) == (good.update, good.checked_at)
    assert "nicht erreichbar" in bad.error
    github["error"] = None
    assert updates.check().error == ""


@pytest.mark.parametrize("code, text", [(404, "nicht zu finden"), (403, "keine weiteren Anfragen"), (500, "Fehler 500")])
def test_http_errors(github, code, text):
    github["error"] = urllib.error.HTTPError("https://api.github.com", code, "", {}, None)
    assert text in updates.check().error


def test_diverged_or_unknown_commit(github, monkeypatch):
    github["status"] = "diverged"
    assert "eigene Änderungen" in updates.check().error
    monkeypatch.setattr(updates, "COMMIT", "")
    assert "nicht bekannt" in updates.check().error


def test_read_commit(tmp_path):
    assert updates.read_commit(tmp_path) == ""
    git = tmp_path / ".git"
    (git / "refs/heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "packed-refs").write_text(f"# pack-refs with: peeled\n{'1' * 40} refs/heads/main\n")
    assert updates.read_commit(tmp_path) == "1" * 40
    (git / "refs/heads/main").write_text("2" * 40 + "\n")
    assert updates.read_commit(tmp_path) == "2" * 40
    (git / "HEAD").write_text("3" * 40 + "\n")
    assert updates.read_commit(tmp_path) == "3" * 40


def test_only_admins_see_it(clients):  # noqa: F811
    admin, anna, ben = clients
    assert 'href="/update" title=' not in admin.get("/").text  # noch nichts bekannt
    r = admin.post("/update")
    assert r.url.path == "/update"
    assert "Version 1.3.0 ist verfügbar" in r.text and "Profilbild für Benutzer" in r.text
    assert "<b>richtig" not in r.text and "install.sh" in r.text
    assert 'href="/update" title="Version 1.3.0 ist verfügbar"' in admin.get("/").text
    for other in (anna, ben):
        assert "/update" not in other.get("/").text
        assert other.get("/update").status_code == 403
        assert other.post("/update").status_code == 403


def test_up_to_date_page(clients, github):  # noqa: F811
    admin, *_ = clients
    assert "Noch nicht geprüft" in admin.get("/update").text
    github["commits"] = []
    page = admin.post("/update").text
    assert "Die Seite ist aktuell" in page and "install.sh" not in page


def test_automatic_check_can_be_disabled(monkeypatch):
    monkeypatch.setattr(updates, "_thread", None)
    updates.start()
    assert updates._thread is None
    monkeypatch.setenv("UPDATE_CHECK", "1")
    monkeypatch.setattr(updates, "_state", updates.State())
    updates.start()
    updates._thread.join(0.5)
    updates.stop()
    assert updates.state().update.version == "1.3.0"


def test_latest_version_channel(github, tmp_path):
    updates.check()
    updates.set_channel("version")
    assert updates.state() == updates.State()  # altes Ergebnis galt für main
    assert (tmp_path / "update-kanal").read_text() == "version\n"  # liest auch install.sh
    found = updates.check().update
    assert github["urls"][-1].startswith(f"https://api.github.com/repos/beyerste/3D/compare/{SHA}...v1.4.0?")
    assert found.available and found.version == "1.4.0"
    github["commits"] = []
    github["status"] = "identical"
    assert updates.check().update == updates.Update()
    github["status"] = "behind"
    newer = updates.check().update
    assert not newer.available and newer.newer_than == "1.4.0"


def test_choose_channel_on_page(clients):  # noqa: F811
    admin, anna, _ = clients
    assert 'value="main" checked' in admin.get("/update").text
    page = admin.post("/update", data={"kanal": "version"}).text
    assert 'value="version" checked' in page and "Version 1.4.0 ist verfügbar" in page
    assert admin.post("/update", data={"kanal": "quatsch"}).status_code == 400
    assert anna.post("/update", data={"kanal": "main"}).status_code == 403
    assert updates.channel() == "version"


def test_install_script_follows_the_choice(tmp_path):
    script = (Path(__file__).parent.parent / "deploy/install.sh").read_text()
    functions = "\n".join(re.search(rf"^{name}\(\) {{\n.*?^}}", script, re.M | re.S)[0] for name in ("read_channel", "choose_target"))
    repo = tmp_path / "repo"

    def git(*args):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", *identity, "-C", str(repo), *args], check=True, capture_output=True)

    def target(channel, old="abc"):
        (tmp_path / "update-kanal").write_text(channel)
        run = f'set -euo pipefail\nAPP_DIR={repo} BRANCH=main OLD_REV={old} DATA_DIR={tmp_path} ENV_FILE=/gibt/es/nicht\n{functions}\nCHANNEL="$(read_channel)"\nchoose_target'
        return subprocess.run(["bash", "-c", run], check=True, capture_output=True, text=True).stdout.strip()

    repo.mkdir()
    git("init", "-q", "-b", "main")
    for tag in ("v1.9.0", "v1.10.0", ""):
        git("commit", "-q", "--allow-empty", "-m", tag or "feat: neuer")
        if tag:
            git("tag", tag)
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    assert target("main") == "origin/main"
    assert target("version") == "HEAD"  # schon neuer: nicht zurück
    assert target("version", old="") == "v1.10.0"  # Neuinstallation
    git("reset", "-q", "--hard", "v1.9.0")
    assert target("version") == "v1.10.0"
    git("tag", "-d", "v1.9.0")
    git("tag", "-d", "v1.10.0")
    assert target("version") == "origin/main"  # noch nie etwas veröffentlicht


@pytest.fixture
def server(tmp_path, monkeypatch):
    """Server mit eingerichtetem Update-Dienst: (Anforderungsdatei, Protokoll)."""
    unit = tmp_path / "update.path"
    unit.touch()
    monkeypatch.setattr(updates, "UPDATE_UNIT", unit)
    monkeypatch.setattr(updates, "UPDATE_LOG", tmp_path / "update.log")
    return tmp_path / "update-anfordern", tmp_path / "update.log"


def test_start_button(clients, server):  # noqa: F811
    admin, anna, ben = clients
    request, log = server
    assert "/update/starten" in admin.post("/update").text
    for other in (anna, ben):
        assert other.post("/update/starten").status_code == 403
        assert other.get("/api/update").status_code == 403
    assert not request.exists()
    page = admin.post("/update/starten").text
    assert request.exists() and "Update läuft" in page and "/update/starten" not in page
    request.unlink()
    log.write_text("Update gestartet\n\x1b[1;34m==>\x1b[0m Code <holen>\n")
    assert admin.get("/api/update").json() == {"active": True, "log": "Update gestartet\n==> Code <holen>"}
    admin.post("/update/starten")  # läuft schon: nicht noch einmal
    assert not request.exists()
    log.write_text("Update gestartet\n== Beendet: 0\n")
    assert admin.get("/api/update").json()["active"] is False
    assert "Letztes Update erfolgreich" in admin.get("/update").text
    log.write_text("kaputt\n== Beendet: 1\n")
    assert "Letztes Update fehlgeschlagen" in admin.get("/update").text


def test_no_button_without_service(clients, monkeypatch, tmp_path):  # noqa: F811
    admin, *_ = clients
    monkeypatch.setattr(updates, "UPDATE_UNIT", tmp_path / "fehlt")
    page = admin.post("/update").text
    assert "/update/starten" not in page and "install.sh" in page
    assert admin.post("/update/starten").status_code == 409


def test_unanswered_request_and_aborted_run(server):
    request, log = server
    assert updates.last_run() == updates.Run()
    log.write_text("Update gestartet\n")
    os.utime(log, (1, 1))
    assert updates.last_run().status == "fehler"
    request.touch()
    assert updates.last_run().status == "wartet"
    os.utime(request, (1, 1))
    assert updates.last_run().status == "fehler"


@pytest.mark.parametrize("code, status", [(0, "fertig"), (3, "fehler")])
def test_update_script(server, tmp_path, code, status):
    """deploy/update.sh führt das install.sh von origin/main aus und räumt die Anforderung weg."""
    request, log = server
    request.touch()
    origin, app_dir = tmp_path / "origin", tmp_path / "app"
    (origin / "deploy").mkdir(parents=True)
    (origin / "deploy/install.sh").write_text(f"echo Skript läuft\nexit {code}\n")
    run = ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false", "-C", str(origin)]
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-q", "-m", "x"], ["clone", "-q", ".", str(app_dir)]):
        subprocess.run([*run, *args], check=True, capture_output=True)
    script = Path(__file__).parent.parent / "deploy/update.sh"
    env = {**os.environ, "APP_DIR": str(app_dir), "REQUEST_FILE": str(request), "LOG_FILE": str(log)}
    assert subprocess.run(["bash", str(script)], env=env).returncode == code
    assert not request.exists()
    assert updates.last_run().status == status
    assert updates.last_run().log == "Update gestartet\nSkript läuft"
