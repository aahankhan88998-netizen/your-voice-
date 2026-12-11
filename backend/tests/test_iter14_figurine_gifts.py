# Iteration 14: 25 normal gifts replaced by 3D chibi figurines (/gifts3d/v2/*.webp, anim=figure), fx gifts intact, sending figurine works
import requests
import pytest
from conftest import API, BASE_URL, new_user, new_room


@pytest.fixture(scope="module")
def gifts():
    r = requests.get(f"{API}/gifts")
    assert r.status_code == 200
    return r.json()


def test_counts(gifts):
    ids = [g["id"] for g in gifts]
    assert len(gifts) == 34
    assert len([i for i in ids if i.startswith("p_")]) == 25
    assert len([i for i in ids if i.startswith("fx_")]) == 9


def test_figurine_fields(gifts):
    for g in gifts:
        if g["id"].startswith("p_"):
            slug = g["id"][2:]
            assert g["image"] == f"/gifts3d/v2/{slug}.webp", g
            assert g["anim"] == "figure", g
            assert "fx" not in g


def test_names_prices(gifts):
    m = {g["id"]: g for g in gifts}
    assert m["p_bouquet"]["name"] == "Rose Girl" and m["p_bouquet"]["price"] == 520
    assert m["p_rocket"]["name"] == "Rocket Hero" and m["p_rocket"]["price"] == 10000
    assert m["p_teddy-bear"]["name"] == "Violin Girl" and m["p_teddy-bear"]["price"] == 999
    p = sorted(g["price"] for g in gifts if g["id"].startswith("p_"))
    assert p[0] == 520 and p[-1] == 10000


def test_images_served(gifts):
    for g in gifts:
        if g["id"].startswith("p_"):
            r = requests.get(f"{BASE_URL}{g['image']}")
            assert r.status_code == 200, g["image"]
            assert "image/webp" in r.headers.get("content-type", ""), (g["image"], r.headers.get("content-type"))
            assert r.content[:4] == b"RIFF" and r.content[8:12] == b"WEBP", g["image"]


def test_send_figurine_gift(gifts):
    a, b = new_user("i14ga"), new_user("i14gb")
    rid = new_room(a, name="TEST_i14_gift")
    a.post(f"{API}/rooms/{rid}/enter", json={})
    b.post(f"{API}/rooms/{rid}/enter", json={})
    before = a.get(f"{API}/wallet").json()
    r = a.post(f"{API}/rooms/{rid}/gift", json={"gift_id": "p_bouquet", "to_user_id": b.me["user_id"], "count": 1})
    assert r.status_code == 200, r.text
    after = a.get(f"{API}/wallet").json()
    assert before.get("coins", 0) - after.get("coins", 0) == 520, (before, after)
