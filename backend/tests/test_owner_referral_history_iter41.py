# Iteration 41: one-phone-one-new-reward rule, owner referral admin, owner history (referrals/payments), event banner broadcast
import os
import uuid
import io
from datetime import datetime, timezone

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
RUN = uuid.uuid4().hex[:6]
S = {"users": {}, "banners": [], "orders": [], "ref_cfg": None}
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def reg(tag):
    s = requests.Session()
    r = s.post(f"{API}/auth/register", json={"email": f"test_{tag}_{RUN}@test.com", "password": "Test@1234", "name": f"TEST_{tag}"})
    assert r.status_code == 200, r.text
    s.user = r.json()
    S["users"][tag] = s
    return s


def uid(t):
    return S["users"][t].user["user_id"]


def did(t):
    return S["users"][t].user["display_id"]


@pytest.fixture(scope="module")
def owner():
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": "owner@ktvroom.com", "password": "Owner@123"})
    if r.status_code != 200:
        pytest.skip("owner login failed")
    return s


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    S["ref_cfg"] = MDB.app_settings.find_one({"key": "referral"}, {"_id": 0})
    yield
    ids = [s.user["user_id"] for s in S["users"].values()]
    MDB.referrals.delete_many({"$or": [{"new_id": {"$in": ids}}, {"old_id": {"$in": ids}}, {"agent_id": {"$in": ids}}]})
    MDB.devices.delete_many({"user_id": {"$in": ids}})
    MDB.wallet_logs.delete_many({"user_id": {"$in": ids}})
    MDB.notifications.delete_many({"user_id": {"$in": ids}})
    MDB.dms.delete_many({"$or": [{"to_id": {"$in": ids}}, {"from_id": {"$in": ids}}]})
    MDB.users.delete_many({"user_id": {"$in": ids}})
    for b in S["banners"]:
        MDB.notifications.delete_many({"ref": b["item_id"]})
        MDB.dms.delete_many({"text": {"$regex": f"^New event: {b['name']}!"}})
        MDB.store_items.delete_one({"item_id": b["item_id"]})
    for o in S["orders"]:
        MDB.payments.delete_one({"order_id": o})
    if S["ref_cfg"] is not None:
        MDB.app_settings.replace_one({"key": "referral"}, S["ref_cfg"])
    else:
        MDB.app_settings.delete_one({"key": "referral"})


# ---- one phone -> one new-user reward ----
class TestPhoneRule:
    def test_setup_and_first_reward(self, owner):
        reg("old"); reg("n1"); reg("n2"); reg("n3")
        S["F1"], S["D1"] = f"fp-{uuid.uuid4().hex}", f"dev-{uuid.uuid4().hex}"
        r = S["users"]["n1"].post(f"{API}/device/ping", json={"device_id": S["D1"], "fp": S["F1"]})
        assert r.status_code == 200
        r = owner.post(f"{API}/referral/send", json={"pairs": [{"old_id": did("old"), "new_id": did("n1")}]})
        assert r.status_code == 200, r.text
        res = r.json()["results"][0]
        assert res["status"] == "ok", res
        doc = MDB.referrals.find_one({"new_id": uid("n1"), "status": "ok"})
        assert S["F1"] in doc["new_fps"] and S["D1"] in doc["new_devices"]

    def test_ok_sends_dm_and_notify(self):
        for t in ("old", "n1"):
            n = S["users"][t].get(f"{API}/notifications").json()
            assert any("Referral reward" in x["text"] for x in n)
            assert any("Referral reward" in x["last_text"] for x in S["users"][t].get(f"{API}/inbox").json())

    def test_same_fp_diff_device_diff_ip_illegal(self, owner):
        r = S["users"]["n2"].post(f"{API}/device/ping", json={"device_id": f"dev-{uuid.uuid4().hex}", "fp": S["F1"]})
        assert r.status_code == 200
        MDB.devices.update_many({"user_id": uid("n2")}, {"$set": {"ip": "10.99.99.99"}})
        r = owner.post(f"{API}/referral/send", json={"pairs": [{"old_id": did("old"), "new_id": did("n2")}]})
        res = r.json()["results"][0]
        assert res["status"] == "illegal"
        assert res["reason"] == "Illegal: this phone already got a new-user reward", res

    def test_same_device_after_old_record_gone_illegal(self, owner):
        # remove n1 device record so the "another ID on same phone" rule doesn't fire; reward history must still block
        MDB.devices.delete_many({"user_id": uid("n1")})
        S["users"]["n3"].post(f"{API}/device/ping", json={"device_id": S["D1"], "fp": f"fp-{uuid.uuid4().hex}"})
        MDB.devices.update_many({"user_id": uid("n3")}, {"$set": {"ip": "10.88.88.88"}})
        res = owner.post(f"{API}/referral/send", json={"pairs": [{"old_id": did("old"), "new_id": did("n3")}]}).json()["results"][0]
        assert res["reason"] == "Illegal: this phone already got a new-user reward", res


# ---- owner referral admin + permissions ----
class TestOwnerReferralAdmin:
    def test_owner_get_cfg(self, owner):
        r = owner.get(f"{API}/dev/referral")
        assert r.status_code == 200, r.text
        assert "config" in r.json() and isinstance(r.json()["agents"], list)

    def test_owner_put_cfg(self, owner):
        cfg = owner.get(f"{API}/dev/referral").json()["config"]
        body = {k: cfg[k] for k in ("old_coins", "new_coins", "phone_prefixes", "extra_domains")}
        r = owner.put(f"{API}/dev/referral", json={**body, "new_coins": 3000001})
        assert r.status_code == 200 and r.json()["new_coins"] == 3000001
        assert owner.get(f"{API}/dev/referral").json()["config"]["new_coins"] == 3000001
        owner.put(f"{API}/dev/referral", json=body)

    def test_owner_grant_access(self, owner):
        a = reg("agent")
        assert a.get(f"{API}/referral").status_code == 403
        r = owner.post(f"{API}/dev/referral/access/{uid('agent')}", json={"value": True})
        assert r.status_code == 200 and r.json()["referral_access"] is True
        assert a.get(f"{API}/referral").status_code == 200
        assert any(x["user_id"] == uid("agent") for x in owner.get(f"{API}/dev/referral").json()["agents"])
        r = owner.post(f"{API}/dev/referral/access/{uid('agent')}", json={"value": False})
        assert a.get(f"{API}/referral").status_code == 403

    def test_owner_referral_page(self, owner):
        r = owner.get(f"{API}/referral")
        assert r.status_code == 200 and "new_coins" in r.json()

    def test_admin_and_user_forbidden(self):
        ad = reg("admin")
        MDB.users.update_one({"user_id": uid("admin")}, {"$set": {"role": "admin"}})
        for path in ("/dev/referral", "/admin/history/referrals", "/admin/history/payments?kind=coins", "/admin/history/payments?kind=vip"):
            assert ad.get(f"{API}{path}").status_code == 403, path
        assert ad.post(f"{API}/dev/referral/access/{uid('admin')}", json={"value": True}).status_code == 403
        u = reg("plain")
        assert u.get(f"{API}/admin/history/payments?kind=vip").status_code == 403


# ---- owner history ----
class TestHistory:
    def test_referral_history(self, owner):
        r = owner.get(f"{API}/admin/history/referrals")
        assert r.status_code == 200, r.text
        d = r.json()
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        row = next((x for x in d["daily"] if x["day"] == today), None)
        assert row and row["ok"] >= 1 and row["illegal"] >= 1 and row["coins"] >= 1
        assert d["items"] and "agent" in d["items"][0] and "new_fps" not in d["items"][0]

    def test_payments_history(self, owner):
        oid = f"TEST_ord_{RUN}"
        S["orders"].append(oid)
        u = reg("payer")
        MDB.payments.insert_one({"order_id": oid, "user_id": uid("payer"), "kind": "vip", "level": 3, "inr": 499, "status": "paid",
                                 "method": "upi", "created_at": datetime.now(timezone.utc).isoformat()})
        before = owner.get(f"{API}/admin/history/payments?kind=vip").json()
        it = next(x for x in before["items"] if x["order_id"] == oid)
        assert it["user"]["user_id"] == uid("payer") and it["inr"] == 499 and it["level"] == 3
        assert before["total_inr"] >= 499 and before["paid_count"] >= 1
        c = owner.get(f"{API}/admin/history/payments?kind=coins")
        assert c.status_code == 200 and all(x["kind"] == "coins" for x in c.json()["items"])
        assert owner.get(f"{API}/admin/history/payments?kind=bad").status_code == 400


# ---- event banner broadcast + event page ----
class TestBroadcast:
    def test_banner_broadcast(self, owner):
        import time
        u = reg("recv")
        name = f"TEST_Evt{RUN}"
        r = owner.post(f"{API}/admin/store", data={"type": "banner", "name": name, "price": "0", "content": "hello"},
                       files={"image": ("b.png", io.BytesIO(PNG), "image/png")})
        assert r.status_code == 200, r.text
        S["banners"].append({"item_id": r.json()["item_id"], "name": name})
        time.sleep(4)
        n = u.get(f"{API}/notifications").json()
        assert any(x["text"].startswith(f"New event: {name}!") for x in n), n
        assert any(x["last_text"].startswith(f"New event: {name}!") for x in u.get(f"{API}/inbox").json())
        owner.delete(f"{API}/admin/store/{r.json()['item_id']}")

    def test_event_join_403(self):
        u = S["users"].get("recv") or reg("recv2")
        assert u.post(f"{API}/events/referral/join", json={"inviter_id": "123456"}).status_code == 403
