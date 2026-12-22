"""Favoriten und zusätzliche Sortierungen."""

import re

from tests.test_rights import clients, create  # noqa: F401


def titles(client, query="sort=az"):
    return re.findall(r'class="card-title">([^<]+)<', client.get("/?" + query).text)


def star(client, mid, on=True):
    return client.post(f"/api/models/{mid}/favorit", json={"favorite": on})


def test_favorites_are_personal(clients):
    _, anna, ben = clients
    a, b = create(anna, "A"), create(anna, "B")
    assert star(ben, b).json() == {"favorite": True}  # auch bei fremden Modellen
    assert star(ben, b).status_code == 200  # nochmal schadet nicht
    assert titles(ben, "sort=az&favorit=1") == ["B"]
    assert titles(ben, "sort=favoriten") == ["B", "A"]
    assert titles(anna, "sort=favoriten") == ["A", "B"]
    assert 'aria-pressed="true"' in ben.get(f"/models/{b}").text
    assert 'aria-pressed="true"' not in anna.get(f"/models/{b}").text
    assert "★ Favoriten" not in anna.get("/?sort=az").text
    star(ben, b, False)
    assert titles(ben, "sort=az&favorit=1") == []


def test_filter_links_keep_favorites(clients):
    _, anna, _ = clients
    star(anna, create(anna, "A", tags="Küche"))
    page = anna.get("/?sort=az&favorit=1").text
    assert re.search(r'href="/\?sort=az&(amp;)?favorit=1&(amp;)?tag=K%C3%BCche"', page)
    assert '<input type="hidden" name="favorit" value="1">' in page


def test_private_model(clients):
    admin, anna, _ = clients
    mid = create(anna, "Geheim")
    anna.post("/api/models/bulk", json={"ids": [mid], "private": True})
    assert star(admin, mid).status_code == 404


def test_sort_by_prints(clients):
    _, anna, _ = clients
    a, b, c, d = (create(anna, t) for t in "ABCD")
    for mid, day, result in ((b, "2026-12-01", "gut"), (b, "2026-12-02", "gut"), (c, "2026-12-10", "gut"),
                             (d, "2026-11-01", "fehl"), (d, "2026-11-02", "fehl"), (d, "2026-11-03", "fehl")):
        anna.post(f"/models/{mid}/drucke", data={"printed_on": day, "result": result})
    assert titles(anna, "sort=gedruckt") == ["C", "B", "D", "A"]
    assert titles(anna, "sort=oft") == ["B", "C", "A", "D"]  # Fehldrucke zählen nicht
    assert titles(anna, "sort=quatsch") == ["A", "B", "C", "D"]


def test_merge_and_user_delete(clients):
    admin, anna, ben = clients
    a, b = create(anna, "A"), create(anna, "B")
    star(ben, a), star(ben, b), star(anna, b)
    anna.post("/api/models/merge", json={"ids": [a, b], "target_id": a})
    assert titles(ben, "sort=az&favorit=1") == titles(anna, "sort=az&favorit=1") == ["A"]
    assert "gelöscht" in admin.post("/benutzer/3/delete").text
