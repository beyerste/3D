"""Status mit einem Klick auf der Detailseite."""

from tests.test_rights import clients, create  # noqa: F401


def test_toggle_to_print(clients):
    _, anna, _ = clients
    mid = create(anna, "Halter")
    anna.post(f"/models/{mid}/status", data={"status": "zu_drucken"})
    page = anna.get(f"/models/{mid}").text
    assert "status-zu_drucken" in page and "✓ Zu drucken" in page
    anna.post(f"/models/{mid}/status", data={"status": ""})
    assert "status-zu_drucken" not in anna.get(f"/models/{mid}").text
    assert anna.post(f"/models/{mid}/status", data={"status": "quatsch"}).status_code == 400


def test_printed_logs_and_sets_status(clients):
    _, anna, _ = clients
    mid = create(anna, "Halter")
    anna.post(f"/models/{mid}/edit", data={"title": "Halter", "filaments": "PETG", "status": "zu_drucken"})
    r = anna.post(f"/models/{mid}/gedruckt", data={"printed_on": "2026-12-22"}, follow_redirects=False)
    assert r.headers["location"] == f"/models/{mid}#druck-1"
    page = anna.get(f"/models/{mid}").text
    assert "status-gedruckt" in page and "22.12.2026" in page and "gelungen" in page
    assert '<span class="filament">PETG</span>' in page
    assert "Nochmal gedruckt" in page
    anna.post(f"/models/{mid}/gedruckt")
    assert anna.get(f"/models/{mid}").text.count('class="print"') == 2


def test_rights(clients):
    _, anna, ben = clients
    mid = create(anna, "Annas")
    assert ben.post(f"/models/{mid}/status", data={"status": "zu_drucken"}).status_code == 403
    assert f"/models/{mid}/status" not in ben.get(f"/models/{mid}").text
    # Eigenen Druck darf Ben eintragen, der Status bleibt Annas Sache
    ben.post(f"/models/{mid}/gedruckt")
    page = anna.get(f"/models/{mid}").text
    assert "von ben" in page and "status-gedruckt" not in page
