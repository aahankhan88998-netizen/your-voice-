# Iteration 39: device ping, developer referral config/access, referral send rules, backpack, gift inbox split, VIP coin-buy block
import os
import uuid
import secrets
from datetime import datetime, timedelta, timezone

import pytest
import requests
from pymongo import MongoClient

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"


def _env(path, key):
    for line in open(path):
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip().strip('"')


MDB = MongoClient(_env("/app/backend/.env", "MONGO_URL"))[_env("/app/backend/.env", "DB_NAME")]
DEV_EMAIL = "aahankhan88998@gmail.com"
RUN = uuid.uuid4().hex[:6]
STATE = {"users": {}, "sessions": [], "covers": [], "rooms": [], "ref_cfg_existed": None}


def reg(tag, domain="test.com"):
    s = requests.Session()
    email = f"TEST_{tag}_{RUN}@{domain}".lower()
    r = s.post(f"{API}/auth/register", json={"email": email, "password": "Test@1234", "name": f"TEST_{tag}"})
    assert r.status_code == 200, r.text
    u = r.json()
    s.user = u
    STATE["users"][tag] = s
    return s


def ping(s, device_id=None, fp=None):
    r = s.post(f"{API}/device/ping", json={"device_id": device_id or f"dev-{uuid.uuid4().hex}", "fp": fp or uuid.uuid4().hex})
    assert r.status_code == 200, r.text
    return r


def did(tag):
    return STATE["users"][tag].user["display_id"]


def uid(tag):
    return STATE["users"][tag].user["user_id"]


def coins(tag):
    return MDB.users.find_one({"user_id": uid(tag)}, {"coins": 1})["coins"]


@pytest.fixture(scope="module")
def dev():
    u = MDB.users.find_one({"email": DEV_EMAIL}, {"_id": 0, "user_id": 1})
    if not u:
        pytest.skip("developer user missing")
    tok = "TEST_" + secrets.token_urlsafe(24)
    MDB.user_sessions.insert_one({"user_id": u["user_id"], "session_token": tok, "expires_at": datetime.now(timezone.utc) + timedelta(hours=2),
                                  "created_at": datetime.now(timezone.utc).isoformat()})
    STATE["sessions"].append(tok)
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {tok}"
    return s


@pytest.fixture(scope="module")
def owner():
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": "owner@ktvroom.com", "password": "Owner@123"})
    if r.status_code != 200:
        pytest.skip("owner login failed")
    return s


@pytest.fixture(scope="module", autouse=True)
def setup_and_cleanup():
    STATE["ref_cfg_existed"] = MDB.app_settings.find_one({"key": "referral"}, {"_id": 0})
    old_iso = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    agent = reg("agent")
    old = reg("old")
    MDB.users.update_one({"user_id": old.user["user_id"]}, {"$set": {"created_at": old_iso}})
    old2 = reg("old2")
    MDB.users.update_one({"user_id": old2.user["user_id"]}, {"$set": {"created_at": old_iso, "coins": 10000}})
    yield
    ids = [s.user["user_id"] for s in STATE["users"].values()]
    MDB.users.delete_many({"user_id": {"$in": ids}})
    MDB.devices.delete_many({"user_id": {"$in": ids}})
    MDB.referrals.delete_many({"agent_id": {"$in": ids}})
    MDB.wallet_logs.delete_many({"user_id": {"$in": ids}})
    MDB.notifications.delete_many({"user_id": {"$in": ids}})
    MDB.dms.delete_many({"to_id": {"$in": ids}})
    MDB.gift_logs.delete_many({"$or": [{"to_id": {"$in": ids}}, {"from_id": {"$in": ids}}]})
    MDB.cover_gifts.delete_many({"cover_id": {"$in": STATE["covers"]}})
    MDB.covers.delete_many({"cover_id": {"$in": STATE["covers"]}})
    MDB.rooms.delete_many({"room_id": {"$in": STATE["rooms"]}})
    MDB.room_presence.delete_many({"room_id": {"$in": STATE["rooms"]}})
    MDB.room_messages.delete_many({"room_id": {"$in": STATE["rooms"]}})
    MDB.user_sessions.delete_many({"session_token": {"$in": STATE["sessions"]}})
    if STATE["ref_cfg_existed"] is None:
        MDB.app_settings.delete_one({"key": "referral"})
    else:
        MDB.app_settings.replace_one({"key": "referral"}, STATE["ref_cfg_existed"], upsert=True)


# ---- device ping ----
class TestDevicePing:
    def test_ping_validation(self):
        s = STATE["users"]["agent"]
        assert s.post(f"{API}/device/ping", json={"device_id": "short", "fp": "x"}).status_code == 422

    def test_ping_records(self):
        s = STATE["users"]["old"]
        dvid = f"dev-old-{RUN}-xxxxxxxx"
        ping(s, dvid)
        d = MDB.devices.find_one({"user_id": uid("old"), "device_id": dvid})
        assert d and d.get("ip")
        assert MDB.users.find_one({"user_id": uid("old")})["signup_device"] == dvid

    def test_ping_unauth(self):
        assert requests.post(f"{API}/device/ping", json={"device_id": "abcdefgh12", "fp": "abcdefgh12"}).status_code == 401


# ---- developer config / access ----
class TestDevReferral:
    def test_owner_not_developer(self, owner):
        assert owner.get(f"{API}/dev/referral").status_code == 403
        assert owner.put(f"{API}/dev/referral", json={"old_coins": 1, "new_coins": 1}).status_code == 403

    def test_dev_get_put(self, dev):
        r = dev.get(f"{API}/dev/referral")
        assert r.status_code == 200, r.text
        assert {"old_coins", "new_coins", "phone_prefixes", "extra_domains"} <= set(r.json()["config"])
        r = dev.put(f"{API}/dev/referral", json={"old_coins": 5000, "new_coins": 2000, "phone_prefixes": ["+1555", " "],
                                                  "extra_domains": [" TESTFAKE-mail.io "]})
        assert r.status_code == 200, r.text
        c = r.json()
        assert c["old_coins"] == 5000 and c["new_coins"] == 2000
        assert c["phone_prefixes"] == ["+1555"] and c["extra_domains"] == ["testfake-mail.io"]
        assert dev.put(f"{API}/dev/referral", json={"old_coins": -1, "new_coins": 1}).status_code == 422

    def test_access_flow(self, dev):
        a = STATE["users"]["agent"]
        assert a.get(f"{API}/referral").status_code == 403
        assert a.post(f"{API}/referral/send", json={"pairs": [{"old_id": "1", "new_id": "2"}]}).status_code == 403
        assert dev.post(f"{API}/dev/referral/access/nope_user", json={"value": True}).status_code == 404
        r = dev.post(f"{API}/dev/referral/access/{uid('agent')}", json={"value": True})
        assert r.status_code == 200 and r.json()["referral_access"] is True
        assert any(x["user_id"] == uid("agent") for x in dev.get(f"{API}/dev/referral").json()["agents"])
        me = a.get(f"{API}/auth/me").json()
        assert me.get("referral_access") is True, "referral_access missing from /auth/me (Me tile depends on it)"
        g = a.get(f"{API}/referral")
        assert g.status_code == 200 and g.json()["old_coins"] == 5000 and g.json()["new_coins"] == 2000
        assert MDB.notifications.find_one({"user_id": uid("agent"), "text": {"$regex": "Referral panel"}})


# ---- referral send rules ----
class TestReferralSend:
    def test_clean_pair_ok(self):
        a = STATE["users"]["agent"]
        n = reg("new1")
        ping(n)
        o0, n0 = coins("old"), coins("new1")
        r = a.post(f"{API}/referral/send", json={"pairs": [{"old_id": did("old"), "new_id": did("new1")}]})
        assert r.status_code == 200, r.text
        row = r.json()["results"][0]
        assert row["status"] == "ok", row
        assert r.json()["sent"] == 1
        assert coins("old") == o0 + 5000 and coins("new1") == n0 + 2000
        for t in ("old", "new1"):
            assert MDB.wallet_logs.find_one({"user_id": uid(t), "kind": "referral"})
            assert MDB.dms.find_one({"to_id": uid(t), "text": {"$regex": "Referral reward"}})
            assert MDB.notifications.find_one({"user_id": uid(t), "type": "system", "text": {"$regex": "Referral reward"}})
        hist = a.get(f"{API}/referral").json()["history"]
        assert any(h["new_display"] == did("new1") and h["status"] == "ok" for h in hist)

    def test_already_rewarded_and_dupe_and_unknown(self):
        a = STATE["users"]["agent"]
        n = reg("new_dup")
        ping(n)
        r = a.post(f"{API}/referral/send", json={"pairs": [
            {"old_id": did("old"), "new_id": did("new1")},
            {"old_id": did("old"), "new_id": did("new_dup")},
            {"old_id": did("old2"), "new_id": did("new_dup")},
            {"old_id": "000000001", "new_id": "000000002"},
            {"old_id": did("old"), "new_id": did("old")},
            {"old_id": "", "new_id": ""},
        ]})
        assert r.status_code == 200
        res = r.json()["results"]
        assert len(res) == 5  # blank row skipped
        assert res[0]["status"] == "illegal" and "already rewarded" in res[0]["reason"]
        assert res[1]["status"] == "ok"
        assert res[2]["status"] == "illegal" and "twice" in res[2]["reason"]
        assert res[3]["status"] == "illegal" and "not found" in res[3]["reason"]
        assert res[4]["status"] == "illegal"

    def test_temp_email_illegal(self):
        a = STATE["users"]["agent"]
        n = reg("tmp", domain="mailinator.com")
        ping(n)
        n2 = reg("tmp2", domain="testfake-mail.io")
        ping(n2)
        o0, n0 = coins("old"), coins("tmp")
        res = a.post(f"{API}/referral/send", json={"pairs": [{"old_id": did("old"), "new_id": did("tmp")},
                                                              {"old_id": did("old"), "new_id": did("tmp2")}]}).json()["results"]
        assert res[0]["status"] == "illegal" and res[0]["reason"].startswith("Illegal") and "temp" in res[0]["reason"].lower()
        assert res[1]["status"] == "illegal" and "temp" in res[1]["reason"].lower()
        assert coins("old") == o0 and coins("tmp") == n0

    def test_temp_phone_illegal(self):
        a = STATE["users"]["agent"]
        n = reg("phone")
        ping(n)
        MDB.users.update_one({"user_id": uid("phone")}, {"$set": {"phone": f"+1555{RUN}0"}})
        res = a.post(f"{API}/referral/send", json={"pairs": [{"old_id": did("old"), "new_id": did("phone")}]}).json()["results"]
        assert res[0]["status"] == "illegal" and "temp number" in res[0]["reason"]

    def test_shared_device_both_illegal(self):
        a = STATE["users"]["agent"]
        shared = f"dev-shared-{RUN}-{uuid.uuid4().hex[:8]}"
        ping(reg("sd1"), shared)
        ping(reg("sd2"), shared)
        b1, b2, ob = coins("sd1"), coins("sd2"), coins("old2")
        res = a.post(f"{API}/referral/send", json={"pairs": [{"old_id": did("old2"), "new_id": did("sd1")},
                                                              {"old_id": did("old2"), "new_id": did("sd2")}]}).json()["results"]
        assert all(r["status"] == "illegal" and "same phone" in r["reason"] for r in res), res
        assert coins("sd1") == b1 and coins("sd2") == b2 and coins("old2") == ob

    def test_clone_app_same_fp_ip(self):
        a = STATE["users"]["agent"]
        fp = "fp-clone-" + uuid.uuid4().hex
        ping(reg("cl1"), fp=fp)
        ping(reg("cl2"), fp=fp)
        res = a.post(f"{API}/referral/send", json={"pairs": [{"old_id": did("old2"), "new_id": did("cl2")}]}).json()["results"]
        assert res[0]["status"] == "illegal" and "clone" in res[0]["reason"].lower(), res

    def test_old_new_same_phone(self):
        a = STATE["users"]["agent"]
        dvid = f"dev-old-{RUN}-xxxxxxxx"  # old's device
        ping(reg("onp"), dvid)
        res = a.post(f"{API}/referral/send", json={"pairs": [{"old_id": did("old"), "new_id": did("onp")}]}).json()["results"]
        assert res[0]["status"] == "illegal" and "same phone" in res[0]["reason"]

    def test_not_new_and_no_device(self):
        a = STATE["users"]["agent"]
        reg("nodev")
        ping(reg("aged"))
        MDB.users.update_one({"user_id": uid("aged")}, {"$set": {"created_at": (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()}})
        res = a.post(f"{API}/referral/send", json={"pairs": [{"old_id": did("old"), "new_id": did("aged")},
                                                              {"old_id": did("old"), "new_id": did("nodev")}]}).json()["results"]
        assert res[0]["status"] == "illegal" and "older than 7 days" in res[0]["reason"]
        assert res[1]["status"] == "illegal" and "device not verified" in res[1]["reason"]

    def test_max_20_pairs(self):
        a = STATE["users"]["agent"]
        assert a.post(f"{API}/referral/send", json={"pairs": [{"old_id": "1", "new_id": str(i)} for i in range(21)]}).status_code == 422
        assert a.post(f"{API}/referral/send", json={"pairs": []}).status_code == 422

    def test_remove_access(self, dev):
        assert dev.post(f"{API}/dev/referral/access/{uid('agent')}", json={"value": False}).status_code == 200
        assert STATE["users"]["agent"].get(f"{API}/referral").status_code == 403
        # re-grant for UI testing
        dev.post(f"{API}/dev/referral/access/{uid('agent')}", json={"value": True})


# ---- VIP coin buy blocked ----
class TestVipBuy:
    def test_vip_buy_403(self):
        r = STATE["users"]["old"].post(f"{API}/vip/1/buy")
        assert r.status_code == 403 and "cannot be bought" in r.json()["detail"]


# ---- backpack + gift inbox split ----
class TestBackpackGifts:
    def test_backpack_empty(self):
        r = STATE["users"]["new1"].get(f"{API}/me/backpack")
        assert r.status_code == 200
        d = r.json()
        assert d["items"] == [] and d["gifts"] == [] and d["vip"] is None

    def test_cover_gift_shows_in_gifts_and_backpack(self):
        rcv, snd = STATE["users"]["new1"], STATE["users"]["old"]
        cid = f"TEST_cover_{RUN}"
        MDB.covers.insert_one({"cover_id": cid, "user_id": uid("new1"), "title": "TEST song", "draft": False, "audio_url": "", "liked_by": [],
                               "comments_count": 0, "plays": 0, "created_at": datetime.now(timezone.utc).isoformat(), "song_id": "", "kind": "solo"})
        STATE["covers"].append(cid)
        r = snd.post(f"{API}/covers/{cid}/gift", json={"gift_id": "p_bouquet", "count": 2})
        assert r.status_code == 200, r.text
        n = rcv.get(f"{API}/notifications", params={"types": "gift"}).json()
        assert any(x["ref"] == cid and "your song" in x["text"] for x in n)
        bp = rcv.get(f"{API}/me/backpack").json()
        g = next(x for x in bp["gifts"] if x["id"] == "p_bouquet")
        assert g["count"] == 2 and g["gift"]["name"] == "Rose Girl"

    def test_room_gift_type_room_gift(self):
        host, snd = STATE["users"]["new_dup"], STATE["users"]["old2"]
        r = host.post(f"{API}/rooms", json={"name": "TEST_room", "mode": "chat"})
        assert r.status_code == 200, r.text
        rid = r.json()["room_id"]
        STATE["rooms"].append(rid)
        assert snd.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
        r = snd.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": uid("new_dup"), "gift_id": "p_bouquet", "count": 1})
        assert r.status_code == 200, r.text
        gifts = host.get(f"{API}/notifications", params={"types": "gift"}).json()
        assert not any("in a room" in x["text"] for x in gifts)
        rg = host.get(f"{API}/notifications", params={"types": "room_gift"}).json()
        assert any("in a room" in x["text"] for x in rg)
        bp = host.get(f"{API}/me/backpack").json()
        assert any(x["id"] == "p_bouquet" for x in bp["gifts"])
