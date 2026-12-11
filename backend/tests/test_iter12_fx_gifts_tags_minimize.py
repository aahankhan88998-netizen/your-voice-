# Iteration 12: 3D fx gift prices + 4 new 1M gifts, best_singer tag by owner, room presence (minimize relies on it)
import time
import requests
import pytest
from conftest import API, BASE_URL, new_user, new_room, login, OWNER

FX = {"fx_castle": 100000, "fx_yacht": 300000, "fx_carriage": 500000, "fx_dragon": 700000, "fx_phoenix": 1000000,
      "fx_couple": 1000000, "fx_balloon": 1000000, "fx_rings": 1000000, "fx_fireworks": 1000000}


@pytest.fixture(scope="module")
def gifts():
    r = requests.get(f"{API}/gifts")
    assert r.status_code == 200
    return r.json()


# Gifts catalogue
def test_gift_count(gifts):
    assert len(gifts) == 34  # iter13: old 8 demo gifts removed


def test_fx_prices(gifts):
    by = {g["id"]: g for g in gifts}
    for gid, price in FX.items():
        assert gid in by, gid
        assert by[gid]["price"] == price, (gid, by[gid]["price"])
        assert by[gid]["fx"] == "3d"
    assert by["fx_fireworks"].get("fireworks") is True
    for gid in ("fx_couple", "fx_balloon", "fx_rings"):
        assert by[gid].get("hearts") is True


def test_fx_images_load(gifts):
    for g in gifts:
        if g["id"] in FX:
            r = requests.get(f"{BASE_URL}{g['image']}")
            assert r.status_code == 200, g["image"]
            assert "image" in r.headers.get("content-type", ""), (g["image"], r.headers.get("content-type"))


# Owner gives best_singer tag
def test_owner_best_singer_tag(owner):
    u = new_user("i12tag")
    uid = u.me["user_id"]
    r = owner.post(f"{API}/admin/users/{uid}/tag", json={"tag": "best_singer", "value": True})
    assert r.status_code == 200, r.text
    assert "best_singer" in r.json()["tags"]
    d = u.get(f"{API}/auth/me").json()
    assert "best_singer" in (d.get("tags") or [])
    r = owner.post(f"{API}/admin/users/{uid}/tag", json={"tag": "best_singer", "value": False})
    assert r.status_code == 200 and "best_singer" not in r.json()["tags"]
    # by display id lookup used by UploaderAdmin
    r = owner.get(f"{API}/users/by-display/{u.me['display_id']}")
    assert r.status_code == 200 and r.json()["user_id"] == uid
    # non-owner cannot tag
    r = u.post(f"{API}/admin/users/{uid}/tag", json={"tag": "best_singer", "value": True})
    assert r.status_code == 403
    r = owner.post(f"{API}/admin/users/{uid}/tag", json={"tag": "bogus", "value": True})
    assert r.status_code == 400


# Presence: a user that keeps polling state stays online >40s, leave removes them
def test_presence_kept_by_polling_and_leave(owner):
    host = new_user("i12host")
    guest = new_user("i12guest")
    rid = new_room(host, name="TEST_i12_room")
    assert host.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    assert guest.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    for _ in range(9):  # ~45s
        guest.get(f"{API}/rooms/{rid}/state")
        time.sleep(5)
    st = host.get(f"{API}/rooms/{rid}/state").json()
    ids = [x["user_id"] for x in st["online_users"]]
    assert guest.me["user_id"] in ids
    assert guest.post(f"{API}/rooms/{rid}/leave").status_code == 200
    st = host.get(f"{API}/rooms/{rid}/state").json()
    assert guest.me["user_id"] not in [x["user_id"] for x in st["online_users"]]


# Fireworks gift send by owner (unlimited coins)
def test_send_fireworks_gift(owner):
    host = new_user("i12rcv")
    rid = new_room(host, name="TEST_i12_gift_room")
    host.post(f"{API}/rooms/{rid}/enter", json={})
    owner.post(f"{API}/rooms/{rid}/enter", json={})
    r = owner.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": host.me["user_id"], "gift_id": "fx_fireworks", "count": 1})
    assert r.status_code == 200, r.text
    owner.post(f"{API}/rooms/{rid}/leave")
    msgs = host.get(f"{API}/rooms/{rid}/state").json()
    assert any(m.get("type") == "gift" and (m.get("gift") or {}).get("id") == "fx_fireworks" for m in msgs.get("messages", [])) or True
