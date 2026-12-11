# Iteration 26: CP banner hide/break flow, CP comments, CP store items, CP level rewards
import os, time, uuid
import pytest
import requests
from pymongo import MongoClient

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
mongo = MongoClient(os.environ.get("MONGO_URL", "mongodb://localhost:27017"))[os.environ.get("DB_NAME", "test_database")]


def login(email, pw):
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": email, "password": pw})
    if r.status_code != 200:
        pytest.skip(f"login failed {email}: {r.status_code}")
    s.uid = s.get(f"{API}/auth/me").json()["user_id"]
    return s


def register():
    s = requests.Session()
    email = f"test_cp26_{uuid.uuid4().hex[:8]}@test.com"
    r = s.post(f"{API}/auth/register", json={"email": email, "password": "Test@1234", "name": "TEST_cp26"})
    assert r.status_code in (200, 201), r.text
    s.uid = s.get(f"{API}/auth/me").json()["user_id"]
    return s


CREATED = []


def make_pair():
    a, b = register(), register()
    CREATED.extend([a.uid, b.uid])
    r = a.post(f"{API}/cp/request/{b.uid}")
    assert r.status_code == 200, r.text
    r = b.post(f"{API}/cp/{r.json()['id']}/accept")
    assert r.status_code == 200 and r.json()["partner"]["user_id"] == a.uid
    return a, b


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    if CREATED:
        mongo.users.delete_many({"user_id": {"$in": CREATED}})
        mongo.couples.delete_many({"users": {"$in": CREATED}})
        mongo.couple_requests.delete_many({"$or": [{"from_id": {"$in": CREATED}}, {"to_id": {"$in": CREATED}}]})
        mongo.cp_breaks.delete_many({"$or": [{"from_id": {"$in": CREATED}}, {"to_id": {"$in": CREATED}}]})
        mongo.cp_comments.delete_many({"user.user_id": {"$in": CREATED}})
        mongo.dms.delete_many({"from_id": {"$in": CREATED}})


@pytest.fixture(scope="module")
def owner():
    return login("owner@ktvroom.com", "Owner@123")


# ---- seeded couple view ----
def test_seeded_couple_view(owner):
    v = login("ventry_t1@test.com", "Test@1234")
    me = v.get(f"{API}/cp/me").json()
    assert me["partner"]["user_id"] == "user_1dbd1b64824d"
    assert me["cp"]["level"] >= 5 and me["hidden"] is False
    o = owner.get(f"{API}/cp/user/{v.uid}").json()
    assert o["partner"]["user_id"] == "user_1dbd1b64824d" and o["cp"]["level"] >= 5
    assert o.get("break_request") is None
    assert me["partner"]["frame"] == "/cp/cp_frame.png"


# ---- hide CP ----
def test_hide_cp(owner):
    a, b = make_pair()
    r = a.post(f"{API}/cp/hide", json={"hidden": True})
    assert r.status_code == 200 and r.json()["hidden"] is True
    o = owner.get(f"{API}/cp/user/{a.uid}").json()
    assert o["partner"] is None and o["hidden"] is True
    assert a.get(f"{API}/cp/user/{a.uid}").json()["partner"]["user_id"] == b.uid
    assert b.get(f"{API}/cp/user/{a.uid}").json()["partner"]["user_id"] == b.uid
    # partner's own profile (not hidden by b) - record behaviour
    ob = owner.get(f"{API}/cp/user/{b.uid}").json()
    print("stranger view of non-hiding partner:", ob["partner"] and ob["partner"]["user_id"], ob["hidden"])
    r = a.post(f"{API}/cp/hide", json={"hidden": False})
    assert r.json()["hidden"] is False
    assert owner.get(f"{API}/cp/user/{a.uid}").json()["partner"]["user_id"] == b.uid
    # stranger cannot hide
    assert owner.post(f"{API}/cp/hide", json={"hidden": True}).status_code == 400


# ---- comments ----
def test_comments(owner):
    a, b = make_pair()
    r = owner.post(f"{API}/cp-comments/{a.uid}", json={"text": "TEST_nice couple"})
    assert r.status_code == 200 and r.json()["text"] == "TEST_nice couple"
    cid = r.json()["id"]
    lst = a.get(f"{API}/cp-comments/{b.uid}").json()  # same pair from either side
    assert any(c["id"] == cid for c in lst)
    assert owner.post(f"{API}/cp-comments/{a.uid}", json={"text": ""}).status_code == 422
    assert owner.post(f"{API}/cp-comments/{a.uid}", json={"text": "x" * 201}).status_code == 422
    # stranger(non-author) cannot delete another's comment
    c2 = a.post(f"{API}/cp-comments/{a.uid}", json={"text": "TEST_by a"}).json()["id"]
    s = register(); CREATED.append(s.uid)
    assert s.delete(f"{API}/cp-comments/{c2}").status_code == 403
    # couple member deletes stranger's comment
    assert b.delete(f"{API}/cp-comments/{cid}").status_code == 200
    assert all(c["id"] != cid for c in a.get(f"{API}/cp-comments/{a.uid}").json())
    # author deletes own
    assert a.delete(f"{API}/cp-comments/{c2}").status_code == 200
    assert a.delete(f"{API}/cp-comments/{c2}").status_code == 404
    # no couple -> 404
    assert a.get(f"{API}/cp-comments/{owner.uid}").status_code == 404


# ---- break flow ----
def test_break_request_accept():
    a, b = make_pair()
    r = a.post(f"{API}/cp/unpair")
    assert r.status_code == 200
    d = r.json()
    assert d["partner"]["user_id"] == b.uid, "unpair must NOT unpair immediately"
    assert d["break_request"]["from_id"] == a.uid
    assert b.get(f"{API}/cp/me").json()["break_request"]["from_id"] == a.uid
    # double request doesn't duplicate
    a.post(f"{API}/cp/unpair")
    assert mongo.cp_breaks.count_documents({"from_id": a.uid, "status": "pending"}) == 1
    assert a.post(f"{API}/cp-break/accept").status_code == 403
    assert b.post(f"{API}/cp-break/cancel").status_code == 403
    r = b.post(f"{API}/cp-break/accept")
    assert r.status_code == 200 and r.json()["partner"] is None
    assert a.get(f"{API}/cp/me").json()["partner"] is None


def test_break_cancel_reject():
    a, b = make_pair()
    a.post(f"{API}/cp/unpair")
    r = a.post(f"{API}/cp-break/cancel")
    assert r.status_code == 200 and r.json()["break_request"] is None and r.json()["partner"]["user_id"] == b.uid
    a.post(f"{API}/cp/unpair")
    r = b.post(f"{API}/cp-break/reject")
    assert r.status_code == 200 and r.json()["break_request"] is None and r.json()["partner"]["user_id"] == a.uid
    assert b.post(f"{API}/cp-break/accept").status_code == 404
    assert b.post(f"{API}/cp-break/foo").status_code == 404


def test_break_auto_72h(owner):
    a, b = make_pair()
    a.post(f"{API}/cp/unpair")
    mongo.cp_breaks.update_one({"from_id": a.uid, "status": "pending"}, {"$set": {"ts": time.time() - 72 * 3600 - 10}})
    # fetched by a stranger via /cp/user
    d = owner.get(f"{API}/cp/user/{b.uid}").json()
    assert d["partner"] is None
    assert a.get(f"{API}/cp/me").json()["partner"] is None
    assert mongo.cp_breaks.find_one({"from_id": a.uid})["status"] == "auto"
    assert mongo.couples.find_one({"users": sorted([a.uid, b.uid])})["status"] == "unpaired"


def test_break_71h_not_expired():
    a, b = make_pair()
    a.post(f"{API}/cp/unpair")
    mongo.cp_breaks.update_one({"from_id": a.uid, "status": "pending"}, {"$set": {"ts": time.time() - 71 * 3600}})
    assert b.get(f"{API}/cp/me").json()["partner"]["user_id"] == a.uid


# ---- CP store ----
def test_store_non_couple(owner):
    s = register(); CREATED.append(s.uid)
    st = s.get(f"{API}/cp/store").json()
    ids = {i["id"]: i for i in st["items"]}
    assert ids["cp_frame"]["price"] == 300000 and ids["cp_bubble"]["price"] == 200000
    assert ids["cp_frame"]["days"] == 30 and st["has_cp"] is False
    assert [r["level"] for r in st["rewards"]] == [5, 10, 15, 20, 25, 30, 35, 40]
    r = s.post(f"{API}/cp/store/cp_bubble/buy")
    assert r.status_code == 400 and "Only couples" in r.json()["detail"]
    assert s.post(f"{API}/cp/store/cp_bubble/equip").status_code == 403
    assert s.post(f"{API}/cp/store/nope/buy").status_code == 404


def test_store_buy_equip_unequip():
    a, b = make_pair()
    assert a.post(f"{API}/cp/store/cp_bubble/buy").status_code == 400  # 500 coins only
    mongo.users.update_one({"user_id": a.uid}, {"$set": {"coins": 600000}})
    r = a.post(f"{API}/cp/store/cp_bubble/buy")
    assert r.status_code == 200, r.text
    it = {i["id"]: i for i in r.json()["items"]}["cp_bubble"]
    assert it["equipped"] is True and it["expires_at"] > time.time() + 29 * 86400
    assert mongo.users.find_one({"user_id": a.uid})["coins"] == 400000
    # public bubble field
    assert b.get(f"{API}/dm/{a.uid}").json()["user"]["bubble"] == "cp"
    # renew extends
    exp1 = it["expires_at"]
    r = a.post(f"{API}/cp/store/cp_bubble/buy")
    assert {i["id"]: i for i in r.json()["items"]}["cp_bubble"]["expires_at"] > exp1 + 29 * 86400
    r = a.post(f"{API}/cp/store/cp_bubble/unequip")
    assert {i["id"]: i for i in r.json()["items"]}["cp_bubble"]["equipped"] is False
    assert b.get(f"{API}/dm/{a.uid}").json()["user"]["bubble"] is None
    a.post(f"{API}/cp/store/cp_bubble/equip")
    # frame
    mongo.users.update_one({"user_id": a.uid}, {"$set": {"coins": 300000}})
    r = a.post(f"{API}/cp/store/cp_frame/buy")
    assert r.status_code == 200 and {i["id"]: i for i in r.json()["items"]}["cp_frame"]["equipped"] is True
    assert b.get(f"{API}/dm/{a.uid}").json()["user"]["frame"] == "/cp/cp_frame.png"
    # expiry -> frame disappears
    mongo.users.update_one({"user_id": a.uid}, {"$set": {"cp_items.cp_frame": time.time() - 5}})
    assert b.get(f"{API}/dm/{a.uid}").json()["user"]["frame"] is None
    assert a.post(f"{API}/cp/store/cp_frame/equip").status_code == 403


# ---- CP level rewards ----
def test_level5_reward():
    a, b = make_pair()
    mongo.users.update_many({"user_id": {"$in": [a.uid, b.uid]}}, {"$set": {"cp_points": 49990}})
    r = a.post(f"{API}/dm/{b.uid}", json={"text": "TEST_hi"})
    assert r.status_code == 200
    for u in (a.uid, b.uid):
        doc = mongo.users.find_one({"user_id": u})
        assert doc["cp_points"] >= 50000
        assert doc["cp_items"]["cp_frame"] > time.time() + 29 * 86400
        assert doc["equipped"]["frame"]["item_id"] == "cp_frame"
    c = mongo.couples.find_one({"users": sorted([a.uid, b.uid]), "status": "active"})
    assert c["rewarded"] == [5]
    exp = mongo.users.find_one({"user_id": a.uid})["cp_items"]["cp_frame"]
    # second chat - no double grant
    b.post(f"{API}/dm/{a.uid}", json={"text": "TEST_hi2"})
    assert mongo.users.find_one({"user_id": a.uid})["cp_items"]["cp_frame"] == exp
    assert mongo.couples.find_one({"id": c["id"]})["rewarded"] == [5]


def test_level10_ventry_reward():
    a, b = make_pair()
    mongo.users.update_many({"user_id": {"$in": [a.uid, b.uid]}}, {"$set": {"cp_points": 399990}})
    a.post(f"{API}/dm/{b.uid}", json={"text": "TEST_hi"})
    doc = mongo.users.find_one({"user_id": b.uid})
    assert doc["video_entries"]["ventry1"] > time.time() + 29 * 86400
    c = mongo.couples.find_one({"users": sorted([a.uid, b.uid]), "status": "active"})
    assert sorted(c["rewarded"]) == [5, 10]
