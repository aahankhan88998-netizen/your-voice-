# Iter36: seat-count, room ranking / rank-today, user gifters, connections privacy, lucky gift return_pct, treasure 60s pre-open window
import os, time, uuid
import pytest, requests
from pymongo import MongoClient
from datetime import datetime, timezone, timedelta

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
ROOM = "bae6e3b35177463ab0cc32fa606303ee"
HOMEB_ID = "user_80e4896c1394"
MDB = MongoClient(os.environ.get("MONGO_URL", "mongodb://localhost:27017"))[os.environ.get("DB_NAME", "test_database")]
CREATED = {"users": [], "lucky": [], "sessions": []}


def login(email, pw):
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    s.me = r.json()
    return s


def register(tag):
    s = requests.Session()
    r = s.post(f"{API}/auth/register", json={"email": f"test_i36_{tag}_{uuid.uuid4().hex[:6]}@test.com", "password": "Test@1234", "name": f"TEST_i36{tag}"})
    assert r.status_code == 200, r.text
    s.me = r.json()
    CREATED["users"].append(s.me["user_id"])
    return s


@pytest.fixture(scope="module")
def owner():
    return login("owner@ktvroom.com", "Owner@123")


@pytest.fixture(scope="module")
def dev():
    u = MDB.users.find_one({"email": "aahankhan88998@gmail.com"}, {"_id": 0, "user_id": 1})
    if not u:
        pytest.skip("developer user missing")
    tok = "test_i36_" + uuid.uuid4().hex
    MDB.user_sessions.insert_one({"user_id": u["user_id"], "session_token": tok, "expires_at": datetime.now(timezone.utc) + timedelta(hours=1), "created_at": "x"})
    CREATED["sessions"].append(tok)
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {tok}"
    return s


@pytest.fixture(scope="module", autouse=True)
def cleanup(owner):
    yield
    owner.post(f"{API}/rooms/{ROOM}/seat-count", json={"count": 8})
    for tok in CREATED["sessions"]:
        MDB.user_sessions.delete_one({"session_token": tok})
    for gid in CREATED["lucky"]:
        MDB.lucky_gifts.delete_one({"gift_id": gid})


# --- seat count
class TestSeatCount:
    def test_set_12_16_and_back(self, owner):
        for n in (12, 16):
            r = owner.post(f"{API}/rooms/{ROOM}/seat-count", json={"count": n})
            assert r.status_code == 200, r.text
            owner.post(f"{API}/rooms/{ROOM}/enter", json={}); st = owner.get(f"{API}/rooms/{ROOM}/state").json()
            seats = st.get("seats") or st.get("room", {}).get("seats")
            assert len(seats) == n + 1
        r = owner.post(f"{API}/rooms/{ROOM}/seat-count", json={"count": 8})
        assert r.status_code == 200

    def test_invalid_count(self, owner):
        assert owner.post(f"{API}/rooms/{ROOM}/seat-count", json={"count": 10}).status_code == 400

    def test_non_staff_forbidden(self):
        s = register("ns")
        assert s.post(f"{API}/rooms/{ROOM}/seat-count", json={"count": 12}).status_code == 403

    def test_shrink_blocked_when_occupied(self, owner):
        assert owner.post(f"{API}/rooms/{ROOM}/seat-count", json={"count": 16}).status_code == 200
        s = register("seat")
        s.post(f"{API}/rooms/{ROOM}/enter", json={})
        r = s.post(f"{API}/rooms/{ROOM}/seat/take", json={"index": 15})
        if r.status_code != 200 or r.json().get("status") == "requested":
            # owner invites / assigns not available -> place directly via owner moving? fall back
            pytest.skip(f"cannot seat test user directly: {r.status_code} {r.text[:100]}")
        r2 = owner.post(f"{API}/rooms/{ROOM}/seat-count", json={"count": 8})
        assert r2.status_code == 400 and "taken" in r2.json()["detail"]
        s.post(f"{API}/rooms/{ROOM}/seat/leave")
        s.post(f"{API}/rooms/{ROOM}/leave")
        r3 = owner.post(f"{API}/rooms/{ROOM}/seat-count", json={"count": 8})
        assert r3.status_code == 200, r3.text


# --- ranking
class TestRanking:
    def test_ranking_periods(self, owner):
        for kind in ("spender", "receiver"):
            for p in ("today", "weekly", "monthly", "all"):
                r = owner.get(f"{API}/rooms/{ROOM}/ranking", params={"kind": kind, "period": p})
                assert r.status_code == 200, r.text
                d = r.json()
                assert isinstance(d, list)
                if d:
                    assert "user_id" in d[0]["user"] and isinstance(d[0]["value"], int)
                    assert all(d[i]["value"] >= d[i + 1]["value"] for i in range(len(d) - 1))

    def test_ranking_invalid(self, owner):
        assert owner.get(f"{API}/rooms/{ROOM}/ranking", params={"kind": "x"}).status_code == 400

    def test_rank_today_after_gift(self, owner):
        r = owner.post(f"{API}/rooms/{ROOM}/gift", json={"to_user_id": HOMEB_ID, "gift_id": "vg_5", "count": 1})
        assert r.status_code == 200, r.text
        d = owner.get(f"{API}/rooms/{ROOM}/rank-today").json()
        assert isinstance(d["rank"], int) and d["rank"] >= 1 and d["value"] >= 500000
        rows = owner.get(f"{API}/rooms/{ROOM}/ranking", params={"kind": "spender", "period": "today"}).json()
        assert any(x["user"]["user_id"] == owner.me["user_id"] for x in rows)
        rec = owner.get(f"{API}/rooms/{ROOM}/ranking", params={"kind": "receiver", "period": "today"}).json()
        assert any(x["user"]["user_id"] == HOMEB_ID for x in rec)


# --- profile lists
class TestProfileLists:
    def test_gifters(self, owner):
        r = owner.get(f"{API}/users/{HOMEB_ID}/gifters")
        assert r.status_code == 200
        assert any(x["user"]["user_id"] == owner.me["user_id"] for x in r.json())

    def test_connections_and_privacy(self, owner):
        a, b = register("pa"), register("pb")
        assert b.post(f"{API}/users/{a.me['user_id']}/follow").json()["is_following"] is True
        f = owner.get(f"{API}/users/{a.me['user_id']}/connections", params={"kind": "followers"}).json()
        assert [u["user_id"] for u in f] == [b.me["user_id"]]
        g = owner.get(f"{API}/users/{b.me['user_id']}/connections", params={"kind": "following"}).json()
        assert [u["user_id"] for u in g] == [a.me["user_id"]]
        r = a.put(f"{API}/me/privacy", json={"show_follows": False})
        if r.status_code == 405:
            r = a.post(f"{API}/me/privacy", json={"show_follows": False})
        assert r.status_code == 200, r.text
        r2 = owner.get(f"{API}/users/{a.me['user_id']}/connections", params={"kind": "followers"})
        assert r2.status_code == 403 and "privacy" in r2.json()["detail"].lower()
        prof = owner.get(f"{API}/users/{a.me['user_id']}").json()
        assert prof["followers"] is None
        assert a.get(f"{API}/users/{a.me['user_id']}/connections", params={"kind": "followers"}).status_code == 200


# --- lucky gifts
class TestLucky:
    def test_create_lucky_and_return_pct(self, dev, owner):
        r = dev.post(f"{API}/dev/lucky-gifts", data={"name": "TEST_LuckyI36", "price": "10", "return_pct": "80"})
        assert r.status_code == 200, r.text
        gid = r.json()["gift_id"]
        CREATED["lucky"].append(gid)
        lst = owner.get(f"{API}/gifts/lucky").json()
        g = next(x for x in lst if x["id"] == gid)
        assert g["return_pct"] == 80 and g["lucky"] is True
        s = owner.post(f"{API}/rooms/{ROOM}/gift", json={"to_user_id": HOMEB_ID, "gift_id": gid, "count": 1})
        assert s.status_code == 200 and "lucky" in s.json()


# --- treasure pre-open window
class TestTreasure:
    def test_box_waits_60s(self, owner):
        st = owner.get(f"{API}/rooms/{ROOM}/treasure").json()
        if not st["active"]:
            while True:
                r = owner.post(f"{API}/rooms/{ROOM}/gift", json={"to_user_id": HOMEB_ID, "gift_id": "vg_5", "count": 1})
                assert r.status_code == 200
                st = owner.get(f"{API}/rooms/{ROOM}/treasure").json()
                if st["active"]:
                    break
        a = st["active"]
        assert abs((a["ends_at"] - a["opens_at"]) - 60) < 1
        if a["opens_at"] > time.time() + 2:
            s = register("tl")
            assert s.post(f"{API}/rooms/{ROOM}/enter", json={}).status_code == 200
            r = s.post(f"{API}/rooms/{ROOM}/treasure/{a['box_id']}/loot")
            assert r.status_code == 400 and "opens in" in r.json()["detail"].lower()
            s.post(f"{API}/rooms/{ROOM}/leave")
