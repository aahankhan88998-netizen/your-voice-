# Iteration 13: old demo gifts removed (34 gifts), fx video field, CP points/levels via gifts, cp_level in public user, unpair clears points
import requests
import pytest
from conftest import API, new_user, new_room

OLD = ["rose", "heart", "mic", "crown", "diamond", "car", "rocket", "castle"]


@pytest.fixture(scope="module")
def gifts():
    r = requests.get(f"{API}/gifts")
    assert r.status_code == 200
    return r.json()


# Gift catalogue
def test_gift_catalogue(gifts):
    ids = [g["id"] for g in gifts]
    assert len(gifts) == 34, len(gifts)
    assert len([i for i in ids if i.startswith("p_")]) == 25
    assert len([i for i in ids if i.startswith("fx_")]) == 9
    for o in OLD:
        assert o not in ids, o


def test_fx_video_field(gifts):
    for g in gifts:
        if g["id"].startswith("fx_"):
            assert g.get("video", "").startswith("/gifts3d/fx/") and g["video"].endswith(".mp4"), g
            assert g["fx"] == "3d"


def test_old_gift_rejected(owner):
    a = new_user("i13og")
    rid = new_room(a, name="TEST_i13_og")
    a.post(f"{API}/rooms/{rid}/enter", json={})
    b = new_user("i13ogb")
    b.post(f"{API}/rooms/{rid}/enter", json={})
    r = a.post(f"{API}/rooms/{rid}/gift", json={"gift_id": "rose", "to_user_id": b.me["user_id"], "count": 1})
    assert r.status_code == 400


@pytest.fixture(scope="module")
def pair():
    a, b = new_user("i13cpa"), new_user("i13cpb")
    r = a.post(f"{API}/cp/request/{b.me['user_id']}")
    assert r.status_code == 200, r.text
    inc = b.get(f"{API}/cp/me").json()["incoming"]
    assert inc
    r = b.post(f"{API}/cp/{inc[0]['id']}/accept")
    assert r.status_code == 200, r.text
    rid = new_room(a, name="TEST_i13_cp")
    assert a.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    assert b.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    return a, b, rid


# CP level / points
def test_cp_initial(pair):
    a, b, _ = pair
    d = a.get(f"{API}/cp/me").json()
    assert d["partner"]["user_id"] == b.me["user_id"]
    assert d["cp"] == {"level": 1, "points": 0, "next_required": 10000, "need": 10000}


def test_cp_points_grow_on_gift(pair, gifts):
    a, b, rid = pair
    cheap = min((g for g in gifts if g["id"].startswith("p_") and not g.get("lucky")), key=lambda g: g["price"])
    r = a.post(f"{API}/rooms/{rid}/gift", json={"gift_id": cheap["id"], "to_user_id": b.me["user_id"], "count": 2})
    assert r.status_code == 200, r.text
    tot = cheap["price"] * 2
    for s in (a, b):
        cp = s.get(f"{API}/cp/me").json()["cp"]
        assert cp["points"] == tot, cp
        assert cp["need"] == 10000 - tot
    # partner gifts back -> accumulate
    r = b.post(f"{API}/rooms/{rid}/gift", json={"gift_id": cheap["id"], "to_user_id": a.me["user_id"], "count": 1})
    assert r.status_code == 200, r.text
    cp = a.get(f"{API}/cp/me").json()["cp"]
    assert cp["points"] == tot + cheap["price"]
    # cp/user view
    cpu = a.get(f"{API}/cp/user/{b.me['user_id']}").json()["cp"]
    assert cpu["points"] == tot + cheap["price"]


def test_non_partner_gift_no_cp(pair, gifts):
    a, b, rid = pair
    c = new_user("i13cpc")
    c.post(f"{API}/rooms/{rid}/enter", json={})
    before = a.get(f"{API}/cp/me").json()["cp"]["points"]
    cheap = min((g for g in gifts if g["id"].startswith("p_") and not g.get("lucky")), key=lambda g: g["price"])
    r = c.post(f"{API}/rooms/{rid}/gift", json={"gift_id": cheap["id"], "to_user_id": a.me["user_id"], "count": 1})
    assert r.status_code == 200, r.text
    assert a.get(f"{API}/cp/me").json()["cp"]["points"] == before
    assert c.get(f"{API}/cp/me").json()["cp"] is None


def test_cp_level_up_and_public(pair, owner):
    a, b, rid = pair
    # bump points to 10k+ via mongo-free route: give coins? use direct DB for level threshold check
    from pymongo import MongoClient
    import os
    from dotenv import load_dotenv
    load_dotenv("/app/backend/.env")
    db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
    db.users.update_many({"user_id": {"$in": [a.me["user_id"], b.me["user_id"]]}}, {"$set": {"cp_points": 50000}})
    cp = a.get(f"{API}/cp/me").json()["cp"]
    assert cp["level"] == 3 and cp["next_required"] == 200000 and cp["need"] == 150000
    db.users.update_many({"user_id": {"$in": [a.me["user_id"], b.me["user_id"]]}}, {"$set": {"cp_points": 20_000_000}})
    cp = a.get(f"{API}/cp/me").json()["cp"]
    assert cp["level"] == 10 and cp["next_required"] is None and cp["need"] == 0
    db.users.update_many({"user_id": {"$in": [a.me["user_id"], b.me["user_id"]]}}, {"$set": {"cp_points": 9999}})
    # public user in room seats/presence includes cp_level
    assert a.post(f"{API}/rooms/{rid}/seat/take", json={"index": 1}).status_code == 200
    st = a.get(f"{API}/rooms/{rid}/state").json()
    seat = next(x for x in st["seats"] if x["index"] == 1)
    assert seat["user"]["cp_level"] == 1 and seat["user"]["cp_partner_id"] == b.me["user_id"]
    u = a.get(f"{API}/users/{b.me['user_id']}")
    if u.status_code == 200:
        assert u.json().get("cp_level") == 1


def test_unpair_clears(pair):
    a, b, _ = pair
    r = a.post(f"{API}/cp/unpair")
    assert r.status_code == 200
    for s in (a, b):
        d = s.get(f"{API}/cp/me").json()
        assert d["partner"] is None and d["cp"] is None
    from pymongo import MongoClient
    import os
    db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
    assert db.users.find_one({"user_id": b.me["user_id"]}).get("cp_points") is None
