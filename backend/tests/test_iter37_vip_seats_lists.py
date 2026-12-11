# Iter37: VIP-gated seat counts (12 -> VIP3, 16 -> VIP4), room admin/block/mute lists + remove actions, user gifters
import os, time, uuid
import pytest, requests
from pymongo import MongoClient

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
MDB = MongoClient(os.environ.get("MONGO_URL"))[os.environ.get("DB_NAME")]
OWNER_ROOM = "bae6e3b35177463ab0cc32fa606303ee"
CREATED = {"users": [], "rooms": []}


def login(email, pw):
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    s.me = r.json()
    return s


def register(tag):
    s = requests.Session()
    r = s.post(f"{API}/auth/register", json={"email": f"test_i37_{tag}_{uuid.uuid4().hex[:6]}@test.com", "password": "Test@1234", "name": f"TEST_i37{tag}"})
    assert r.status_code == 200, r.text
    s.me = r.json()
    CREATED["users"].append(s.me["user_id"])
    return s


def set_vip(uid, level, alive=True):
    MDB.users.update_one({"user_id": uid}, {"$set": {"vip": level > 0, "vip_level": level, "vip_expires_at": time.time() + (86400 if alive else -86400)}})


@pytest.fixture(scope="module")
def owner():
    return login("owner@ktvroom.com", "Owner@123")


@pytest.fixture(scope="module")
def host():
    s = register("host")
    r = s.post(f"{API}/rooms", json={"name": "TEST_i37_room", "mode": "chat"})
    assert r.status_code == 200, r.text
    s.room = r.json()["room_id"]
    CREATED["rooms"].append(s.room)
    return s


@pytest.fixture(scope="module", autouse=True)
def cleanup(owner):
    yield
    owner.post(f"{API}/rooms/{OWNER_ROOM}/seat-count", json={"count": 8})
    for rid in CREATED["rooms"]:
        MDB.rooms.delete_one({"room_id": rid, "name": "TEST_i37_room"})
        MDB.room_messages.delete_many({"room_id": rid})
        MDB.room_presence.delete_many({"room_id": rid})
    for uid in CREATED["users"]:
        MDB.user_sessions.delete_many({"user_id": uid})
        MDB.users.delete_one({"user_id": uid})


def seats_of(s, rid):
    s.post(f"{API}/rooms/{rid}/enter", json={})
    r = s.get(f"{API}/rooms/{rid}/state")
    assert r.status_code == 200, r.text
    return r.json()


# --- seat-count VIP gate
class TestSeatVip:
    def test_no_vip_12_forbidden(self, host):
        set_vip(host.me["user_id"], 0)
        r = host.post(f"{API}/rooms/{host.room}/seat-count", json={"count": 12})
        assert r.status_code == 403 and "VIP 3" in r.json()["detail"], r.text

    def test_no_vip_8_ok(self, host):
        r = host.post(f"{API}/rooms/{host.room}/seat-count", json={"count": 8})
        assert r.status_code == 200, r.text

    def test_vip2_12_forbidden(self, host):
        set_vip(host.me["user_id"], 2)
        r = host.post(f"{API}/rooms/{host.room}/seat-count", json={"count": 12})
        assert r.status_code == 403 and "VIP 3" in r.json()["detail"]

    def test_vip3_16_forbidden_12_ok(self, host):
        set_vip(host.me["user_id"], 3)
        r = host.post(f"{API}/rooms/{host.room}/seat-count", json={"count": 16})
        assert r.status_code == 403 and "VIP 4" in r.json()["detail"], r.text
        r = host.post(f"{API}/rooms/{host.room}/seat-count", json={"count": 12})
        assert r.status_code == 200 and r.json()["count"] == 12
        assert len(seats_of(host, host.room)["seats"]) == 13

    def test_expired_vip5_forbidden(self, host):
        set_vip(host.me["user_id"], 5, alive=False)
        r = host.post(f"{API}/rooms/{host.room}/seat-count", json={"count": 16})
        assert r.status_code == 403 and "VIP 4" in r.json()["detail"]

    @pytest.mark.parametrize("lv", [4, 9])
    def test_vip4plus_16_ok(self, host, lv):
        set_vip(host.me["user_id"], lv)
        r = host.post(f"{API}/rooms/{host.room}/seat-count", json={"count": 16})
        assert r.status_code == 200, r.text
        assert len(seats_of(host, host.room)["seats"]) == 17
        r = host.post(f"{API}/rooms/{host.room}/seat-count", json={"count": 12})
        assert r.status_code == 200

    def test_back_to_8_without_vip(self, host):
        set_vip(host.me["user_id"], 0)
        r = host.post(f"{API}/rooms/{host.room}/seat-count", json={"count": 8})
        assert r.status_code == 200
        assert len(seats_of(host, host.room)["seats"]) == 9

    def test_invalid_count(self, host):
        r = host.post(f"{API}/rooms/{host.room}/seat-count", json={"count": 10})
        assert r.status_code == 400

    def test_app_owner_bypass(self, owner):
        r = owner.post(f"{API}/rooms/{OWNER_ROOM}/seat-count", json={"count": 16})
        assert r.status_code == 200, r.text
        r = owner.post(f"{API}/rooms/{OWNER_ROOM}/seat-count", json={"count": 8})
        assert r.status_code == 200

    def test_non_staff_forbidden(self, owner):
        g = register("guest")
        set_vip(g.me["user_id"], 9)
        r = g.post(f"{API}/rooms/{OWNER_ROOM}/seat-count", json={"count": 12})
        assert r.status_code == 403 and "owner or admins" in r.json()["detail"]


# --- admin/block/mute lists
class TestRoomLists:
    def test_admin_block_mute_lists(self, host):
        a, b, m = register("adm"), register("blk"), register("mut")
        rid = host.room
        for u, act in ((a, "admin"), (b, "block"), (m, "mute")):
            r = host.post(f"{API}/rooms/{rid}/users/{u.me['user_id']}/{act}")
            assert r.status_code == 200, r.text
        st = seats_of(host, rid)
        assert a.me["user_id"] in [x["user_id"] for x in st["admins"]]
        assert b.me["user_id"] in [x["user_id"] for x in st["blocked_users"]]
        assert m.me["user_id"] in [x["user_id"] for x in st["muted_users"]]
        # room admin cannot unadmin; lists hidden for non-staff
        r = a.post(f"{API}/rooms/{rid}/users/{m.me['user_id']}/unmute")
        assert r.status_code == 200
        r = host.post(f"{API}/rooms/{rid}/users/{m.me['user_id']}/mute")
        g = register("viewer")
        st_g = seats_of(g, rid)
        assert st_g["blocked_users"] == [] and st_g["muted_users"] == []
        for u, act in ((a, "unadmin"), (b, "unblock"), (m, "unmute")):
            r = host.post(f"{API}/rooms/{rid}/users/{u.me['user_id']}/{act}")
            assert r.status_code == 200, r.text
        st = seats_of(host, rid)
        assert st["admins"] == [] and st["blocked_users"] == [] and st["muted_users"] == []

    def test_admin_cannot_unadmin(self, host):
        a1, a2 = register("a1"), register("a2")
        for u in (a1, a2):
            host.post(f"{API}/rooms/{host.room}/users/{u.me['user_id']}/admin")
        r = a1.post(f"{API}/rooms/{host.room}/users/{a2.me['user_id']}/unadmin")
        assert r.status_code == 403
        for u in (a1, a2):
            host.post(f"{API}/rooms/{host.room}/users/{u.me['user_id']}/unadmin")


# --- gifters endpoint
class TestGifters:
    def test_gifters_shape(self, owner):
        r = owner.get(f"{API}/users/{owner.me['user_id']}/gifters")
        assert r.status_code == 200
        data = r.json()
        assert isinstance(data, list)
        if data:
            assert "user" in data[0] and "value" in data[0]
            vals = [d["value"] for d in data]
            assert vals == sorted(vals, reverse=True)
