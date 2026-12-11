# Iteration 40: Invite&Earn referral event, event banners (store type banner), Golden Crystal hourly gift pool + settle loop
import io
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from pymongo import MongoClient

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
ROOM = "bae6e3b35177463ab0cc32fa606303ee"


def _env(key):
    for line in open("/app/backend/.env"):
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip().strip('"')


MDB = MongoClient(_env("MONGO_URL"))[_env("DB_NAME")]
RUN = uuid.uuid4().hex[:6]
S = {"users": {}, "banners": [], "pool_keys": []}
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


def reg(tag, domain="test.com", ping=True):
    s = requests.Session()
    email = f"test_{tag}_{RUN}@{domain}".lower()
    r = s.post(f"{API}/auth/register", json={"email": email, "password": "Test@1234", "name": f"TEST_{tag}"})
    assert r.status_code == 200, r.text
    s.user = r.json()
    S["users"][tag] = s
    if ping:
        r = s.post(f"{API}/device/ping", json={"device_id": f"dev-{uuid.uuid4().hex}", "fp": uuid.uuid4().hex})
        assert r.status_code == 200, r.text
    return s


def coins(s):
    return MDB.users.find_one({"user_id": s.user["user_id"]}, {"coins": 1}).get("coins", 0)


@pytest.fixture(scope="module")
def owner():
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": "owner@ktvroom.com", "password": "Owner@123"})
    assert r.status_code == 200
    s.user = r.json()
    return s


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    ids = [s.user["user_id"] for s in S["users"].values()]
    if ids:
        MDB.referrals.delete_many({"new_id": {"$in": ids}})
        MDB.devices.delete_many({"user_id": {"$in": ids}})
        MDB.wallet_logs.delete_many({"user_id": {"$in": ids}})
        MDB.room_presence.delete_many({"user_id": {"$in": ids}})
        MDB.user_sessions.delete_many({"user_id": {"$in": ids}})
        MDB.notifications.delete_many({"user_id": {"$in": ids}})
        MDB.dms.delete_many({"$or": [{"from_id": {"$in": ids}}, {"to_id": {"$in": ids}}]})
        MDB.room_messages.delete_many({"room_id": ROOM, "user.user_id": {"$in": ids}})
        MDB.gift_pools.update_many({"status": "open"}, {"$pull": {"candidates": {"user_id": {"$in": ids}}}})
        if S.get("pool_added"):
            MDB.gift_pools.update_one({"key": int(time.time() // 3600)}, {"$inc": {"amount": -S["pool_added"]}})
        MDB.users.delete_many({"user_id": {"$in": ids}})
    for b in S["banners"]:
        MDB.store_items.delete_one({"item_id": b})
    for k in S["pool_keys"]:
        MDB.gift_pools.delete_one({"key": k})


# ---------- referral event ----------
class TestReferralEvent:
    def test_get_event(self):
        a = reg("inv")
        r = a.get(f"{API}/events/referral")
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["coins"] == 3_000_000 and d["prizes"] == [20_000_000, 15_000_000, 10_000_000]
        st = datetime.fromtimestamp(d["start"], timezone.utc)
        en = datetime.fromtimestamp(d["end"], timezone.utc)
        assert st.day == 10 and en.day == 10 and st.timestamp() <= time.time() < en.timestamp()
        assert d["my_id"] == a.user["display_id"] and d["can_join"] is True and d["joined"] is False

    def test_join_credits_both(self):
        time.sleep(1.1)
        a = S["users"]["inv"]
        b = reg("newu")
        ca, cb = coins(a), coins(b)
        r = b.post(f"{API}/events/referral/join", json={"inviter_id": a.user["display_id"]})
        assert r.status_code == 200, r.text
        assert coins(a) - ca == 3_000_000 and coins(b) - cb == 3_000_000
        d = b.get(f"{API}/events/referral").json()
        assert d["joined"] is True and d["can_join"] is False
        da = a.get(f"{API}/events/referral").json()
        assert da["my_invites"] == 1
        assert any(x["user"]["user_id"] == a.user["user_id"] and x["invites"] == 1 for x in da["leaderboard"])

    def test_join_again_rejected(self):
        a, b = S["users"]["inv"], S["users"]["newu"]
        r = b.post(f"{API}/events/referral/join", json={"inviter_id": a.user["display_id"]})
        assert r.status_code == 400 and "already rewarded" in r.text

    def test_temp_mail_illegal(self):
        a = S["users"]["inv"]
        c = reg("tmp", domain="mailinator.com")
        r = c.post(f"{API}/events/referral/join", json={"inviter_id": a.user["display_id"]})
        assert r.status_code == 400 and "Illegal" in r.text

    def test_no_device_illegal(self):
        a = S["users"]["inv"]
        c = reg("nodev", ping=False)
        r = c.post(f"{API}/events/referral/join", json={"inviter_id": a.user["display_id"]})
        assert r.status_code == 400 and "device" in r.text

    def test_old_user_cannot_join(self):
        a = S["users"]["inv"]
        d = reg("old")
        MDB.users.update_one({"user_id": d.user["user_id"]}, {"$set": {"created_at": (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()}})
        assert d.get(f"{API}/events/referral").json()["can_join"] is False
        r = d.post(f"{API}/events/referral/join", json={"inviter_id": a.user["display_id"]})
        assert r.status_code == 400 and "Not a new user" in r.text

    def test_unknown_inviter(self):
        c = S["users"]["nodev"]
        r = c.post(f"{API}/events/referral/join", json={"inviter_id": "00000000999"})
        assert r.status_code == 400


# ---------- event banners ----------
class TestBanners:
    def test_add_banner_and_get(self, owner):
        files = {"image": ("b.png", io.BytesIO(PNG), "image/png"), "page_image": ("p.png", io.BytesIO(PNG), "image/png")}
        data = {"type": "banner", "name": f"TEST_Banner_{RUN}", "price": "0", "content": "Hello event\nVisit https://example.com/info now", "link": "https://example.com/join"}
        r = owner.post(f"{API}/admin/store", data=data, files=files)
        assert r.status_code == 200, r.text
        b = r.json()
        S["banners"].append(b["item_id"])
        assert b["content"].startswith("Hello event") and b["link"] == "https://example.com/join" and b["page_image"]
        g = owner.get(f"{API}/banners/{b['item_id']}")
        assert g.status_code == 200 and g.json()["link"] == "https://example.com/join"
        lst = owner.get(f"{API}/banners").json()
        assert any(x["item_id"] == b["item_id"] for x in lst)

    def test_banner_404(self, owner):
        assert owner.get(f"{API}/banners/nonexistent123").status_code == 404

    def test_banner_requires_staff(self):
        s = S["users"]["inv"]
        r = s.post(f"{API}/admin/store", data={"type": "banner", "name": "TEST_x"}, files={"image": ("b.png", io.BytesIO(PNG), "image/png")})
        assert r.status_code == 403


# ---------- golden crystal pool ----------
class TestPool:
    def test_gift_list_has_golden_crystal(self, owner):
        r = owner.get(f"{API}/pool")
        assert r.status_code == 200
        d = r.json()
        assert d["gift"]["id"] == "golden_crystal" and d["gift"]["price"] == 1000 and d["max"] == 6
        assert d["ends_at"] > time.time()

    def test_send_pool_gift(self, owner):
        u = reg("poolsender")
        MDB.users.update_one({"user_id": u.user["user_id"]}, {"$set": {"coins": 50000}})
        assert u.post(f"{API}/rooms/{ROOM}/enter", json={}).status_code == 200
        rcv_id = MDB.rooms.find_one({"room_id": ROOM})["owner_id"]
        results = []
        for _ in range(12):
            before_pool = owner.get(f"{API}/pool").json()["amount"]
            c0 = coins(u)
            d0 = MDB.users.find_one({"user_id": rcv_id}, {"diamonds": 1}).get("diamonds", 0)
            r = u.post(f"{API}/rooms/{ROOM}/gift", json={"to_user_id": rcv_id, "gift_id": "golden_crystal", "count": 1})
            assert r.status_code == 200, r.text
            S["pool_added"] = S.get("pool_added", 0) + 300
            p = r.json()["pool"]
            results.append(p)
            assert coins(u) - c0 == -1000 + p["back"]
            assert MDB.users.find_one({"user_id": rcv_id}, {"diamonds": 1}).get("diamonds", 0) - d0 == 700
            assert owner.get(f"{API}/pool").json()["amount"] - before_pool == 300
            if p["candidate"]:
                assert p["back"] == 500, f"candidate back should be 500, got {p['back']}"
            else:
                assert p["back"] in (100, 200, 300)
        print("pool results", results)
        cands = [x for x in results if x["candidate"]]
        assert len(cands) <= 1
        if cands:
            assert any(c["user_id"] == u.user["user_id"] for c in owner.get(f"{API}/pool").json()["candidates"])


class TestPoolSettle:
    def test_settle_with_candidate_and_rollover(self, owner):
        w = reg("poolwin")
        cur = int(time.time() // 3600)
        k1, k2 = cur - 1000 - int(RUN, 16) % 500, cur - 2000 - int(RUN, 16) % 500
        S["pool_keys"] += [k1, k2]
        pu = {"user_id": w.user["user_id"], "name": "TEST_poolwin", "display_id": w.user["display_id"]}
        MDB.gift_pools.insert_one({"key": k1, "amount": 12345, "status": "open", "candidates": [{"user_id": w.user["user_id"], "user": pu, "ts": time.time()}]})
        MDB.gift_pools.insert_one({"key": k2, "amount": 0, "status": "open", "candidates": []})
        c0 = coins(w)
        for _ in range(16):
            time.sleep(2.5)
            if MDB.gift_pools.find_one({"key": k1})["status"] == "settled":
                break
        p = MDB.gift_pools.find_one({"key": k1})
        assert p["status"] == "settled" and p["winner"]["user_id"] == w.user["user_id"]
        assert coins(w) - c0 == 12345
        assert MDB.wallet_logs.find_one({"user_id": w.user["user_id"], "kind": "pool", "coins": 12345})
        assert MDB.gift_pools.find_one({"key": k2})["status"] == "rolled"
