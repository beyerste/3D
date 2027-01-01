"""Hinweis für Admins auf eine neue Version bei GitHub."""

import urllib.error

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
def github(monkeypatch):
    """Antwort von GitHub vorgeben: Liste der neuen Commits oder ein Fehler."""
    answer = {"commits": NEW, "status": "ahead", "error": None, "urls": []}

    def fetch(url):
        answer["urls"].append(url)
        if answer["error"]:
            raise answer["error"]
        page = int(url.rsplit("=", 1)[1])
        part = answer["commits"][(page - 1) * updates.PAGE_SIZE : page * updates.PAGE_SIZE]
        return {"status": answer["status"], "total_commits": len(answer["commits"]), "commits": part}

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
