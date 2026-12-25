"""„Gedruckt“ zieht das Filament von den passenden Spulen ab und fragt nach, wenn das nicht eindeutig ist."""

import html
import io

import pytest

from tests.test_rights import clients, create  # noqa: F401
from tests.test_slices import make
from tests.test_spools import add_spool, remaining


def plate(*filaments):
    rows = "".join(f'<filament type="{t}" color="{c}" used_g="{g}"/>' for t, c, g in filaments)
    return f'<plate><metadata key="index" value="1"/><metadata key="weight" value="{sum(f[2] for f in filaments)}"/>{rows}</plate>'


def upload(client, *files, **data):
    r = client.post(
        "/models", data={"title": "A", **data}, follow_redirects=False,
        files=[("files", (f"teil{i}.3mf", io.BytesIO(make(*plates)))) for i, plates in enumerate(files)],
    )
    return int(r.headers["location"].rsplit("/", 1)[1])


def printed(client, mid, **data):
    """Klick auf „Gedruckt“; True = eingetragen, False = Nachfrage."""
    r = client.post(f"/models/{mid}/gedruckt", data={"printed_on": "2026-12-24", **data}, follow_redirects=False)
    assert r.status_code == 303
    if "#druck-" in r.headers["location"]:
        return True
    assert r.headers["location"] == f"/models/{mid}/gedruckt?printed_on=2026-12-24"
    assert "Noch kein Druck eingetragen" in client.get(f"/models/{mid}").text
    return False


def question(client, mid):
    r = client.get(f"/models/{mid}/gedruckt?printed_on=2026-12-24")
    assert r.status_code == 200
    return html.unescape(r.text)


RED, BLUE = ("PLA", "#FF0000", 40), ("PETG", "#0000FF", 5.5)


def test_deducts_each_color(clients):
    _, anna, _ = clients
    red, blue = add_spool(anna), add_spool(anna, material="PETG", color="#1020D0", color_name="Blau", sealed="1")
    other = add_spool(anna, color="#0000ff", color_name="Blau")  # richtige Farbe, falsches Material
    mid = upload(anna, [plate(RED, BLUE), plate(RED)])
    assert printed(anna, mid)
    assert (remaining(anna, red), remaining(anna, blue), remaining(anna, other)) == ("920", "994", "1000")
    assert "original verpackt</span>" not in anna.get("/filament").text
    page = anna.get(f"/models/{mid}").text
    assert "PLA Rot 80 g" in page and "PETG Blau 5,5 g" in page and "status-gedruckt" in page
    anna.post("/drucke/1/loeschen")
    assert remaining(anna, red) == "1000"


def test_missing_color_asks(clients):
    _, anna, _ = clients
    red = add_spool(anna)
    mid = upload(anna, [plate(RED, ("PLA", "#00AE42", 12))])
    assert not printed(anna, mid)
    assert remaining(anna, red) == "1000"
    page = question(anna, mid)
    assert "PLA Grün" in page and "Farbe nicht im Lager" in page and 'value="2026-12-24"' in page
    assert page.count(f'value="{red}" selected') == 1  # Rot ist schon gewählt, Grün muss man wählen
    # Antwort: Grün nicht abziehen
    r = anna.post(f"/models/{mid}/drucke", data={"usage_spool": [str(red), "0"], "usage_grams": ["40", "12"]}, follow_redirects=False)
    assert r.status_code == 303
    assert remaining(anna, red) == "960"
    assert "status-gedruckt" in anna.get(f"/models/{mid}").text


def test_print_without_deduction(clients):
    _, anna, _ = clients
    red = add_spool(anna)
    mid = upload(anna, [plate(BLUE)])
    assert printed(anna, mid, ohne_abzug="1")
    assert remaining(anna, red) == "1000"


@pytest.mark.parametrize("spools, chosen", [
    # Offene vor verpackten, wenig Rest zuerst, aber es muss reichen
    ([{"sealed": "1"}, {"remaining_grams": "500"}, {"remaining_grams": "200"}, {"remaining_grams": "30"}], 2),
    ([{"remaining_grams": "30"}, {"sealed": "1"}], 1),
    # Genaue Farbe vor ähnlicher
    ([{"color": "#C12E1F", "remaining_grams": "300"}, {}], 1),
    ([{"material": "PLA-CF"}, {"material": "PLA MATTE"}], 1),
])
def test_choice(clients, spools, chosen):
    _, anna, _ = clients
    ids = [add_spool(anna, **s) for s in spools]
    before = [int(remaining(anna, i)) for i in ids]
    assert printed(anna, upload(anna, [plate(RED)]))
    used = [b - int(remaining(anna, i)) for b, i in zip(before, ids)]
    assert used == [40 if n == chosen else 0 for n in range(len(ids))]


@pytest.mark.parametrize("spools, filaments, problem", [
    ([{"color": "#C12E1F"}, {"color": "#9D2235"}], [RED], "mehrere ähnliche Spulen"),
    ([{}, {"material": "PLA MATTE"}], [RED], "mehrere ähnliche Spulen"),
    ([{"remaining_grams": "30"}], [RED], "auf keiner passenden Spule ist genug"),
    # Zwei Rottöne auf derselben Spule: zusammen reicht der Rest nicht
    ([{"remaining_grams": "60"}], [RED, ("PLA", "#EE0000", 40)], "auf keiner passenden Spule ist genug"),
    ([{"material": "PETG"}], [RED], "kein PLA im Lager"),
    ([{}], [("PLA", "", 40)], "Farbe unbekannt"),
])
def test_unclear_asks(clients, spools, filaments, problem):
    _, anna, _ = clients
    for s in spools:
        add_spool(anna, **s)
    mid = upload(anna, [plate(*filaments)])
    assert not printed(anna, mid)
    assert problem in question(anna, mid)


def test_unknown_amount_asks(clients):
    _, anna, _ = clients
    mid = create(anna, "STL ohne Menge")
    assert printed(anna, mid)  # ohne Spulen im Lager keine Nachfrage
    anna.post("/drucke/1/loeschen")
    add_spool(anna)
    assert not printed(anna, mid)
    assert "Menge unbekannt" in question(anna, mid)


def test_several_parts_ask_unless_amount_is_manual(clients):
    _, anna, _ = clients
    red = add_spool(anna)
    mid = upload(anna, [plate(RED)], [plate(RED)])
    assert not printed(anna, mid)
    page = question(anna, mid)
    assert "mehrere Teile" in page and 'value="80.0"' in page
    anna.post(f"/models/{mid}/edit", data={"title": "A", "grams": "100"})
    assert printed(anna, mid)
    assert remaining(anna, red) == "900"


def test_status_in_edit_form_asks(clients):
    _, anna, _ = clients
    mid = upload(anna, [plate(RED)])

    def save(status):
        return anna.post(f"/models/{mid}/edit", data={"title": "A", "status": status}, follow_redirects=False).headers["location"]

    assert save("gedruckt") == f"/models/{mid}"  # kein Lager
    save("")
    add_spool(anna)
    assert save("gedruckt") == f"/models/{mid}/gedruckt"
    assert save("gedruckt") == f"/models/{mid}"  # nur beim Wechsel


def test_private_model_hidden(clients):
    admin, anna, _ = clients
    mid = upload(anna, [plate(RED)])
    anna.post("/api/models/bulk", json={"ids": [mid], "private": True})
    assert admin.get(f"/models/{mid}/gedruckt").status_code == 404


def test_print_form_preselects_spool(clients):
    _, anna, _ = clients
    red = add_spool(anna)
    page = anna.get(f"/models/{upload(anna, [plate(RED, BLUE)])}").text
    assert page.count(f'value="{red}" selected') == 1
