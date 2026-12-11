# Iteration 9: Manual UPI payments (dev settings upi_id/upi_name, /pay/upi, /pay/mine, dev approvals), partial DevSettings, /pay/verify 503
import os
import json
import uuid
import copy
from datetime import datetime, timedelta, timezone
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from conftest import API, new_user, login, OWNER

load_dotenv("/app/backend/.env")
_db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
TEST_UPI = "testupi9@okaxis"
CREATED_ORDERS = []


def _settings_payload(s, **over):
    keys = ("welcome_coins", "welcome_message", "welcome_frame", "welcome_entry", "vip_levels", "wealth_levels", "charm_levels")
    p = {k: copy.deepcopy(s.get(k)) for k in keys}
    p.update(over)
    return p


@pytest.fixture(scope="module")
def dev():
    u = _db.users.find_one({"email": "aahankhan88998@gmail.com"})
    if not u:
        pytest.skip("developer user missing")
    tok = "test_session_it9_" + uuid.uuid4().hex
    _db.user_sessions.insert_one({"user_id": u["user_id"], "session_token": tok,
                                  "expires_at": datetime.now(timezone.utc) + timedelta(hours=1), "created_at": datetime.now(timezone.utc)})
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {tok}"
    orig = s.get(f"{API}/dev/settings").json()
    yield s, orig
    # restore: upi empty, vip price_inr, packs, reaction_price
    s.put(f"{API}/dev/settings", json=_settings_payload(orig, recharge_packs=orig["recharge_packs"], reaction_price=orig["reaction_price"],
                                                         upi_id=orig.get("upi_id") or "", upi_name=orig.get("upi_name") or ""))
    if not orig.get("upi_id"):
        _db.app_settings.update_one({"key": "global"}, {"$unset": {"upi_id": "", "upi_name": ""}})
    _db.payments.delete_many({"order_id": {"$in": CREATED_ORDERS}})
    _db.user_sessions.delete_one({"session_token": tok})


@pytest.fixture(scope="module")
def users():
    return new_user("it9A"), new_user("it9B")


def _utr():
    return "TESTUTR" + uuid.uuid4().hex[:10].upper()


class TestDevSettingsPartial:
    def test_partial_put_keeps_packs_and_price(self, dev):
        s, orig = dev
        r = s.put(f"{API}/dev/settings", json=_settings_payload(orig))
        assert r.status_code == 200, r.text
        d = s.get(f"{API}/dev/settings").json()
        assert d["recharge_packs"] == orig["recharge_packs"] and len(d["recharge_packs"]) > 0
        assert d["reaction_price"] == orig["reaction_price"]

    def test_save_upi(self, dev, users):
        s, orig = dev
        vl = copy.deepcopy(orig["vip_levels"])
        vl[0]["price_inr"] = 11
        r = s.put(f"{API}/dev/settings", json=_settings_payload(orig, vip_levels=vl, upi_id="  " + TEST_UPI + " ", upi_name="TEST Name"))
        assert r.status_code == 200, r.text
        assert r.json()["upi_id"] == TEST_UPI
        c = users[0].get(f"{API}/pay/config").json()
        assert c["upi_id"] == TEST_UPI and c["upi_name"] == "TEST Name"
        assert c["enabled"] is False
        assert c["vip_levels"][0]["price_inr"] == 11
        assert c["packs"] == orig["recharge_packs"]


class TestUpiPay:
    def test_coins_pending(self, dev, users):
        a = users[0]
        utr = _utr()
        r = a.post(f"{API}/pay/upi", json={"kind": "coins", "pack": 0, "utr": utr})
        assert r.status_code == 200, r.text
        d = r.json()
        CREATED_ORDERS.append(d["order_id"])
        assert d["status"] == "pending" and d["method"] == "upi" and d["utr"] == utr and d["order_id"].startswith("upi_")
        assert d["coins"] == dev[1]["recharge_packs"][0]["coins"] and "_id" not in d
        mine = a.get(f"{API}/pay/mine").json()
        assert any(p["order_id"] == d["order_id"] and p["status"] == "pending" for p in mine)
        # duplicate UTR (case-insensitive)
        r2 = a.post(f"{API}/pay/upi", json={"kind": "coins", "pack": 1, "utr": utr.lower()})
        assert r2.status_code == 400, r2.text

    @pytest.mark.parametrize("utr", ["12345", "ABC-12345", "abc 12345", "A" * 31])
    def test_invalid_utr(self, dev, users, utr):
        assert users[0].post(f"{API}/pay/upi", json={"kind": "coins", "pack": 0, "utr": utr}).status_code == 422

    def test_vip_no_price_400(self, dev, users):
        assert users[0].post(f"{API}/pay/upi", json={"kind": "vip", "level": 2, "utr": _utr()}).status_code == 400

    def test_non_dev_403(self, dev, users):
        assert users[0].get(f"{API}/dev/upi-payments").status_code == 403
        assert login(**OWNER).get(f"{API}/dev/upi-payments").status_code == 403
        assert users[0].post(f"{API}/dev/upi-payments/x/approve").status_code == 403

    def test_approve_coins(self, dev, users):
        s, orig = dev
        a = users[0]
        before = a.get(f"{API}/auth/me").json()["coins"]
        d = a.post(f"{API}/pay/upi", json={"kind": "coins", "pack": 1, "utr": _utr()}).json()
        CREATED_ORDERS.append(d["order_id"])
        lst = s.get(f"{API}/dev/upi-payments", params={"status": "pending"}).json()
        row = next(p for p in lst if p["order_id"] == d["order_id"])
        assert row["user"]["user_id"] == a.me["user_id"] and row["to"]["user_id"] == a.me["user_id"]
        r = s.post(f"{API}/dev/upi-payments/{d['order_id']}/approve")
        assert r.status_code == 200, r.text
        after = a.get(f"{API}/auth/me").json()["coins"]
        assert after - before == orig["recharge_packs"][1]["coins"]
        assert s.post(f"{API}/dev/upi-payments/{d['order_id']}/approve").status_code == 404
        assert s.post(f"{API}/dev/upi-payments/{d['order_id']}/reject").status_code == 404
        assert a.get(f"{API}/auth/me").json()["coins"] == after
        paid = s.get(f"{API}/dev/upi-payments", params={"status": "paid"}).json()
        assert any(p["order_id"] == d["order_id"] for p in paid)
        mine = a.get(f"{API}/pay/mine").json()
        assert next(p for p in mine if p["order_id"] == d["order_id"])["status"] == "paid"

    def test_reject(self, dev, users):
        s, _ = dev
        a = users[0]
        before = a.get(f"{API}/auth/me").json()["coins"]
        d = a.post(f"{API}/pay/upi", json={"kind": "coins", "pack": 0, "utr": _utr()}).json()
        CREATED_ORDERS.append(d["order_id"])
        assert s.post(f"{API}/dev/upi-payments/{d['order_id']}/reject").status_code == 200
        assert a.get(f"{API}/auth/me").json()["coins"] == before
        assert s.post(f"{API}/dev/upi-payments/{d['order_id']}/approve").status_code == 404
        rej = s.get(f"{API}/dev/upi-payments", params={"status": "rejected"}).json()
        assert any(p["order_id"] == d["order_id"] for p in rej)
        n = _db.notifications.find_one({"user_id": a.me["user_id"], "text": {"$regex": "reject"}})
        assert n is not None
        assert s.post(f"{API}/dev/upi-payments/{d['order_id']}/bogus").status_code == 400

    def test_vip_gift_approve(self, dev, users):
        s, orig = dev
        a, b = users
        b_before = _db.users.find_one({"user_id": b.me["user_id"]})
        d = a.post(f"{API}/pay/upi", json={"kind": "vip", "level": 1, "to_display_id": b.me["display_id"], "utr": _utr()})
        assert d.status_code == 200, d.text
        d = d.json()
        CREATED_ORDERS.append(d["order_id"])
        assert d["to_user_id"] == b.me["user_id"] and d["gift"] is True and d["inr"] == 11
        assert s.post(f"{API}/dev/upi-payments/{d['order_id']}/approve").status_code == 200
        bu = _db.users.find_one({"user_id": b.me["user_id"]})
        assert bu["vip_level"] >= 1 and bu["vip"] is True
        assert bu["vip_expires_at"] > datetime.now(timezone.utc).timestamp() + 29 * 86400
        assert bu["coins"] == b_before["coins"] + (orig["vip_levels"][0].get("bonus_coins") or 0)
        au = _db.users.find_one({"user_id": a.me["user_id"]})
        assert not au.get("vip_level")

    def test_vip_unknown_recipient(self, dev, users):
        assert users[0].post(f"{API}/pay/upi", json={"kind": "vip", "level": 1, "to_display_id": "000000x", "utr": _utr()}).status_code == 404


class TestUpiDisabled:
    def test_no_upi_503(self, dev, users):
        s, orig = dev
        r = s.put(f"{API}/dev/settings", json=_settings_payload(orig, upi_id=""))
        assert r.status_code == 200
        assert users[0].get(f"{API}/pay/config").json()["upi_id"] == ""
        assert users[0].post(f"{API}/pay/upi", json={"kind": "coins", "pack": 0, "utr": _utr()}).status_code == 503

    def test_verify_503_without_keys(self, users):
        a = users[0]
        oid = "order_TEST" + uuid.uuid4().hex[:10]
        _db.payments.insert_one({"order_id": oid, "user_id": a.me["user_id"], "kind": "coins", "status": "created", "inr": 10, "coins": 1})
        CREATED_ORDERS.append(oid)
        r = a.post(f"{API}/pay/verify", json={"razorpay_order_id": oid, "razorpay_payment_id": "pay_x", "razorpay_signature": "x"})
        assert r.status_code == 503, r.text
