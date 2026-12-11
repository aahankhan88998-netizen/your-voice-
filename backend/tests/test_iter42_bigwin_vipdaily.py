# Iteration 42: Color Card big-win banner state, VIP daily coins admin + payout
import os
import time
import uuid
import pytest
import requests
from pymongo import MongoClient

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
mc = MongoClient(os.environ.get("MONGO_URL", "mongodb://localhost:27017"))
db = mc[os.environ.get("DB_NAME", "test_database")]
TEST_LEVEL = "8"  # no real active VIP8 users at test time


def login(email, pw):
    s = requests.Session()
    r = s.post(f"{BASE_URL}/api/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    tok = r.json().get("access_token") or r.json().get("token")
    if tok:
        s.headers["Authorization"] = f"Bearer {tok}"
    return s


@pytest.fixture(scope="module")
def owner():
    return login("owner@ktvroom.com", "Owner@123")


@pytest.fixture(scope="module")
def vip_user():
    email = f"test_vipd_{uuid.uuid4().hex[:6]}@test.com"
    s = requests.Session()
    r = s.post(f"{BASE_URL}/api/auth/register", json={"email": email, "password": "Test@1234", "name": "TEST_VipDaily"})
    assert r.status_code in (200, 201), r.text
    s = login(email, "Test@1234")
    me = s.get(f"{BASE_URL}/api/auth/me").json()
    uid = me["user_id"]
    db.users.update_one({"user_id": uid}, {"$set": {"vip_level": int(TEST_LEVEL), "vip": True, "vip_expires_at": time.time() + 86400 * 5}})
    yield s, uid
    db.users.delete_one({"user_id": uid})
    db.wallet_logs.delete_many({"user_id": uid})
    db.notifications.delete_many({"user_id": uid})


# ---- VIP daily admin ----
class TestVipDailyAdmin:
    def test_get_requires_admin(self, vip_user):
        s, _ = vip_user
        assert s.get(f"{BASE_URL}/api/admin/vip-daily").status_code == 403
        assert s.put(f"{BASE_URL}/api/admin/vip-daily", json={"daily": {"2": 5}}).status_code == 403

    def test_get_shape(self, owner):
        r = owner.get(f"{BASE_URL}/api/admin/vip-daily")
        assert r.status_code == 200
        d = r.json()
        assert set(d.keys()) == {str(i) for i in range(1, 10)}

    def test_put_clamps_and_persists(self, owner):
        r = owner.put(f"{BASE_URL}/api/admin/vip-daily", json={"daily": {"2": -50, "3": 0}})
        assert r.status_code == 200
        assert r.json()["2"] == 0
        r = owner.put(f"{BASE_URL}/api/admin/vip-daily", json={"daily": {"x": 5}})
        assert r.status_code == 200

    def test_put_invalid_type(self, owner):
        r = owner.put(f"{BASE_URL}/api/admin/vip-daily", json={"daily": {"2": "abc"}})
        assert r.status_code == 422


# ---- VIP daily payout ----
class TestVipDailyPayout:
    def test_payout_once(self, owner, vip_user):
        s, uid = vip_user
        c0 = db.users.find_one({"user_id": uid})["coins"]
        r = owner.put(f"{BASE_URL}/api/admin/vip-daily", json={"daily": {TEST_LEVEL: 321}})
        try:
            assert r.status_code == 200 and r.json()[TEST_LEVEL] == 321
            cfg = s.get(f"{BASE_URL}/api/pay/config").json()
            lv = next(v for v in cfg["vip_levels"] if v["level"] == int(TEST_LEVEL))
            assert lv["daily_coins"] == 321
            paid = False
            for _ in range(16):
                time.sleep(2.5)
                if db.wallet_logs.find_one({"user_id": uid, "kind": "vip_daily"}):
                    paid = True
                    break
            assert paid, "no vip_daily payout within 40s"
            u = db.users.find_one({"user_id": uid})
            assert u["coins"] == c0 + 321
            assert u.get("vip_daily_day")
            assert db.notifications.count_documents({"user_id": uid}) >= 1
            time.sleep(45)  # two more loops
            u2 = db.users.find_one({"user_id": uid})
            assert u2["coins"] == c0 + 321
            assert db.wallet_logs.count_documents({"user_id": uid, "kind": "vip_daily"}) == 1
        finally:
            owner.put(f"{BASE_URL}/api/admin/vip-daily", json={"daily": {TEST_LEVEL: 0}})
        assert owner.get(f"{BASE_URL}/api/admin/vip-daily").json()[TEST_LEVEL] == 0


# ---- Color Card big win ----
class TestGameBigWin:
    def test_bet_validation(self, owner):
        r = owner.post(f"{BASE_URL}/api/game/bet", json={"cards": ["black", "pink", "blue", "white", "red"], "amount": 10000})
        assert r.status_code == 422
        r = owner.post(f"{BASE_URL}/api/game/bet", json={"cards": ["black"], "amount": 123})
        assert r.status_code in (400,)
