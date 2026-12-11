# Iteration 48: visitors list, backpack multi-VIP use/remove, room no_entry_fx, colour card amounts,
# store item days / timed_items, family badge on profile
import os
import io
import time
import uuid
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv

load_dotenv("/app/frontend/.env")
load_dotenv("/app/backend/.env")
BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
mdb = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c63000100000500010d0a2db40000000049454e44ae426082")

CREATED = {"users": [], "items": [], "families": [], "rooms": []}


def login(ident, pw):
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": ident, "password": pw})
    assert r.status_code == 200, r.text
    return s


def register():
    s = requests.Session()
    em = f"TEST_it48_{uuid.uuid4().hex[:8]}@test.com"
    r = s.post(f"{API}/auth/register", json={"email": em, "password": "Test@1234", "name": f"TEST_{em[9:15]}"})
    assert r.status_code == 200, r.text
    u = r.json()
    CREATED["users"].append(u["user_id"])
    return s, u


@pytest.fixture(scope="module")
def owner():
    return login("owner@ktvroom.com", "Owner@123")


@pytest.fixture(scope="module")
def ua():
    return register()


@pytest.fixture(scope="module")
def ub():
    return register()


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    for fid in CREATED["families"]:
        mdb.families.delete_one({"family_id": fid})
    for rid in CREATED["rooms"]:
        mdb.rooms.delete_one({"room_id": rid})
        mdb.room_presence.delete_many({"room_id": rid})
        mdb.messages.delete_many({"room_id": rid})
    for iid in CREATED["items"]:
        mdb.store_items.delete_one({"item_id": iid})
    for uid in CREATED["users"]:
        mdb.users.delete_one({"user_id": uid})
        mdb.profile_visits.delete_many({"$or": [{"user_id": uid}, {"visitor_id": uid}]})
        mdb.game_bets.delete_many({"user_id": uid})
        mdb.notifications.delete_many({"user_id": uid})


# Visitors list on Me page
def test_visitors_list(ua, ub):
    sa, a = ua
    sb, b = ub
    r = sb.get(f"{API}/users/{a['user_id']}")
    assert r.status_code == 200
    r = sa.get(f"{API}/users/{a['user_id']}/connections", params={"kind": "visitors"})
    assert r.status_code == 200
    ids = [x["user_id"] for x in r.json()]
    assert b["user_id"] in ids


# Backpack: multiple VIPs listed, Use/Remove toggles equipped frame
def test_backpack_multi_vip_and_toggle(owner, ua):
    sa, a = ua
    for lv in (2, 5):
        r = owner.post(f"{API}/admin/users/{a['user_id']}/vip-level", json={"level": lv, "days": 30})
        assert r.status_code == 200, r.text
    bp = sa.get(f"{API}/me/backpack").json()
    levels = [v["level"] for v in bp["vips"]]
    assert 2 in levels and 5 in levels, levels
    v5 = next(v for v in bp["vips"] if v["level"] == 5)
    slots = [i["slot"] for i in v5["items"]]
    print("VIP5 slots", slots, "VIP2 slots", [i["slot"] for i in next(v for v in bp["vips"] if v["level"] == 2)["items"]])
    assert "frame" in slots
    me = sa.get(f"{API}/auth/me").json()
    assert me["equipped"]["frame"]["item_id"] == "vip5"
    # Remove
    r = sa.post(f"{API}/me/backpack/vip-item", json={"level": 5, "slot": "frame", "on": False})
    assert r.status_code == 200
    me = sa.get(f"{API}/auth/me").json()
    assert not (me["equipped"].get("frame") or {}).get("item_id")
    # Use VIP2 frame
    r = sa.post(f"{API}/me/backpack/vip-item", json={"level": 2, "slot": "frame", "on": True})
    assert r.status_code == 200
    me = sa.get(f"{API}/auth/me").json()
    assert me["equipped"]["frame"]["item_id"] == "vip2"
    bp = sa.get(f"{API}/me/backpack").json()
    v2 = next(v for v in bp["vips"] if v["level"] == 2)
    assert next(i for i in v2["items"] if i["slot"] == "frame")["equipped"] is True
    # Use VIP5 again
    r = sa.post(f"{API}/me/backpack/vip-item", json={"level": 5, "slot": "frame", "on": True})
    assert r.status_code == 200
    assert sa.get(f"{API}/auth/me").json()["equipped"]["frame"]["item_id"] == "vip5"


def test_vip_item_invalid_and_not_owned(ua, ub):
    sa, _ = ua
    sb, _ = ub
    assert sa.post(f"{API}/me/backpack/vip-item", json={"level": 5, "slot": "hat", "on": True}).status_code == 400
    # user B never had VIP 7
    r = sb.post(f"{API}/me/backpack/vip-item", json={"level": 7, "slot": "frame", "on": True})
    assert r.status_code == 400, r.text


# Room: no_entry_fx setting
def test_room_no_entry_fx(ua, ub):
    sa, a = ua
    r = sa.post(f"{API}/rooms", json={"name": "TEST_it48 room", "mode": "chat"})
    assert r.status_code == 200, r.text
    rid = r.json()["room_id"]
    CREATED["rooms"].append(rid)
    assert sa.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    st = sa.get(f"{API}/rooms/{rid}/state").json()
    assert st["room"]["no_entry_fx"] is False
    assert st["room"].get("online", 0) >= 1
    r = sa.patch(f"{API}/rooms/{rid}", json={"no_entry_fx": True})
    assert r.status_code == 200, r.text
    st = sa.get(f"{API}/rooms/{rid}/state").json()
    assert st["room"]["no_entry_fx"] is True
    # non-staff cannot patch
    sb, _ = ub
    sb.post(f"{API}/rooms/{rid}/enter", json={})
    assert sb.patch(f"{API}/rooms/{rid}", json={"no_entry_fx": False}).status_code == 403
    st = sa.get(f"{API}/rooms/{rid}/state").json()
    print("online_users", len(st.get("online_users", [])), "online", st["room"].get("online"))
    # seat take / leave
    r = sb.post(f"{API}/rooms/{rid}/seat/take", json={"index": 3})
    print("seat take", r.status_code, r.text[:200])
    if r.status_code == 200:
        r = sb.post(f"{API}/rooms/{rid}/seat/leave")
        assert r.status_code == 200, r.text
        st = sa.get(f"{API}/rooms/{rid}/state").json()
        b_id = mdb.users.find_one({"user_id": {"$in": CREATED["users"][1:]}}, {"user_id": 1})
        assert all(s.get("user_id") != b_id["user_id"] for s in st["room"].get("seats", st.get("seats", [])))


# Colour card amounts
def test_game_amounts_and_big_bet(ua):
    sa, a = ua
    st = sa.get(f"{API}/game/state").json()
    assert 200000 in st["amounts"] and 500000 in st["amounts"]
    mdb.users.update_one({"user_id": a["user_id"]}, {"$set": {"coins": 1_000_000}})
    card = st["cards"][0]["id"]
    for _ in range(25):
        r = sa.post(f"{API}/game/bet", json={"cards": [card], "amount": 200000})
        if r.status_code == 200:
            break
        assert "closed" in r.text.lower(), r.text
        time.sleep(2)
    assert r.status_code == 200, r.text
    assert r.json()["coins"] == 800000
    # bet not in list rejected
    assert sa.post(f"{API}/game/bet", json={"cards": [card], "amount": 300000}).status_code == 400


# Store item with days; buying records timed_items expiry
def test_store_item_days_and_buy(owner, ub):
    files = {"image": ("f.png", io.BytesIO(PNG), "image/png")}
    r = owner.post(f"{API}/admin/store", data={"type": "frame", "name": "TEST_it48 frame", "price": "10", "days": "30"}, files=files)
    assert r.status_code == 200, r.text
    item = r.json()
    CREATED["items"].append(item["item_id"])
    assert item["days"] == 30
    sb, b = ub
    lst = sb.get(f"{API}/store").json()
    got = next((x for x in lst if x["item_id"] == item["item_id"]), None)
    assert got and got["days"] == 30
    r = sb.post(f"{API}/store/{item['item_id']}/buy")
    assert r.status_code == 200, r.text
    assert item["item_id"] in r.json()["owned"]
    u = mdb.users.find_one({"user_id": b["user_id"]}, {"timed_items": 1})
    ti = next(x for x in u.get("timed_items", []) if x["item_id"] == item["item_id"])
    assert abs(ti["exp"] - (time.time() + 30 * 86400)) < 600


# Family badge on profile
def test_family_on_profile(ua, ub):
    sa, a = ua
    sb, b = ub
    r = sa.post(f"{API}/families", json={"name": f"TEST_F{uuid.uuid4().hex[:5]}"})
    assert r.status_code == 200, r.text
    fid = r.json()["family_id"]
    CREATED["families"].append(fid)
    assert sb.post(f"{API}/families/{fid}/join").status_code == 200
    r = sa.post(f"{API}/families/{fid}/requests/{b['user_id']}/approve")
    assert r.status_code == 200, r.text
    pa = sb.get(f"{API}/users/{a['user_id']}").json()
    pb = sa.get(f"{API}/users/{b['user_id']}").json()
    assert pa["family"]["family_id"] == fid
    assert pb["family"]["family_id"] == fid
