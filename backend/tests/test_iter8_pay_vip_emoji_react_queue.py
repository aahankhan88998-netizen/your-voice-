# Iteration 8: Razorpay disabled flows, VIP/packs dev settings, by-display, uploader, seat emoji, paid reactions, singing queue reorder/remove
import os
import uuid
import copy
from datetime import datetime, timedelta, timezone
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from conftest import API, new_user, new_room, login, OWNER

load_dotenv("/app/backend/.env")
_db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]


@pytest.fixture(scope="module")
def dev():
    u = _db.users.find_one({"email": "aahankhan88998@gmail.com"})
    if not u:
        pytest.skip("developer user missing")
    tok = "test_session_it8_" + uuid.uuid4().hex
    _db.user_sessions.insert_one({"user_id": u["user_id"], "session_token": tok,
                                  "expires_at": datetime.now(timezone.utc) + timedelta(hours=1), "created_at": datetime.now(timezone.utc)})
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {tok}"
    yield s
    _db.user_sessions.delete_one({"session_token": tok})


@pytest.fixture(scope="module")
def users():
    return new_user("it8A"), new_user("it8B")


# ---- Payments disabled ----
class TestPayDisabled:
    def test_config_disabled(self, users):
        d = users[0].get(f"{API}/pay/config").json()
        assert d["enabled"] is False
        assert isinstance(d["packs"], list) and len(d["packs"]) > 0
        assert len(d["vip_levels"]) == 9
        assert all("price_inr" in v and "days" in v for v in d["vip_levels"])

    def test_order_coins_503(self, users):
        r = users[0].post(f"{API}/pay/order", json={"kind": "coins", "pack": 0})
        assert r.status_code == 503
        assert "configure nahi" in r.json()["detail"]

    def test_order_vip_503_or_400(self, users):
        r = users[0].post(f"{API}/pay/order", json={"kind": "vip", "level": 1})
        assert r.status_code in (503, 400), r.text

    def test_order_invalid_pack(self, users):
        assert users[0].post(f"{API}/pay/order", json={"kind": "coins", "pack": 999}).status_code == 400

    def test_order_vip_gift_unknown_recipient(self, users):
        r = users[0].post(f"{API}/pay/order", json={"kind": "vip", "level": 1, "to_display_id": "000000x"})
        assert r.status_code in (404, 400)

    def test_order_bad_kind(self, users):
        assert users[0].post(f"{API}/pay/order", json={"kind": "foo"}).status_code == 422

    def test_verify_unknown(self, users):
        r = users[0].post(f"{API}/pay/verify", json={"razorpay_order_id": "order_x", "razorpay_payment_id": "p", "razorpay_signature": "s"})
        assert r.status_code == 404

    def test_webhook_invalid(self):
        r = requests.post(f"{API}/pay/webhook", data=b'{"event":"payment.captured"}', headers={"x-razorpay-signature": "bad"})
        assert r.status_code == 400

    def test_by_display(self, users):
        a, b = users
        r = a.get(f"{API}/users/by-display/{b.me['display_id']}")
        assert r.status_code == 200 and r.json()["user_id"] == b.me["user_id"]
        assert "password_hash" not in r.json() and "email" not in r.json()
        assert a.get(f"{API}/users/by-display/nope000").status_code == 404


# ---- Developer settings: VIP inr/bonus/days, packs, reaction price ----
class TestDevSettings:
    def test_save_and_reload(self, dev, users):
        orig = dev.get(f"{API}/dev/settings").json()
        new = copy.deepcopy(orig)
        new.pop("_id", None)
        new["vip_levels"][0].update({"price_inr": 123, "bonus_coins": 456, "days": 7})
        new["recharge_packs"] = (orig.get("recharge_packs") or []) + [{"inr": 77, "coins": 7777}]
        new["reaction_price"] = 25
        try:
            r = dev.put(f"{API}/dev/settings", json=new)
            assert r.status_code == 200, r.text
            g = dev.get(f"{API}/dev/settings").json()
            assert g["vip_levels"][0]["price_inr"] == 123 and g["vip_levels"][0]["bonus_coins"] == 456 and g["vip_levels"][0]["days"] == 7
            assert g["recharge_packs"][-1] == {"inr": 77, "coins": 7777}
            assert g["reaction_price"] == 25
            c = users[0].get(f"{API}/pay/config").json()
            assert c["packs"][-1] == {"inr": 77, "coins": 7777}
            assert c["vip_levels"][0]["price_inr"] == 123
            # invalid pack rejected
            bad = copy.deepcopy(new); bad["recharge_packs"] = [{"inr": 0, "coins": 5}]
            assert dev.put(f"{API}/dev/settings", json=bad).status_code == 422
        finally:
            orig.pop("_id", None)
            rr = dev.put(f"{API}/dev/settings", json=orig)
            assert rr.status_code == 200, rr.text

    def test_owner_not_developer(self, owner):
        assert owner.get(f"{API}/dev/settings").status_code == 403

    def test_uploader_give_remove(self, dev, users):
        b = users[1]
        r = dev.post(f"{API}/admin/users/{b.me['user_id']}/uploader", json={"value": True})
        assert r.status_code == 200 and r.json()["track_uploader"] is True
        assert _db.users.find_one({"user_id": b.me["user_id"]})["track_uploader"] is True
        r = dev.post(f"{API}/admin/users/{b.me['user_id']}/uploader", json={"value": False})
        assert r.status_code == 200
        assert _db.users.find_one({"user_id": b.me["user_id"]})["track_uploader"] is False

    def test_uploader_forbidden_for_user(self, users):
        assert users[0].post(f"{API}/admin/users/{users[1].me['user_id']}/uploader", json={"value": True}).status_code == 403


# ---- Seat emoji + paid reactions ----
class TestEmojiReact:
    def test_emoji(self, users):
        a, b = users
        rid = new_room(a, "chat")
        a.post(f"{API}/rooms/{rid}/enter", json={})
        b.post(f"{API}/rooms/{rid}/enter", json={})
        # not seated -> 400
        assert b.post(f"{API}/rooms/{rid}/emoji", json={"code": "1f602"}).status_code == 400
        assert a.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0}).json()["status"] == "seated"
        assert a.post(f"{API}/rooms/{rid}/emoji", json={"code": "bad"}).status_code == 400
        assert a.post(f"{API}/rooms/{rid}/emoji", json={"code": "1f602"}).status_code == 200
        msgs = b.get(f"{API}/rooms/{rid}/messages").json() if b.get(f"{API}/rooms/{rid}/messages").status_code == 200 else None
        m = list(_db.room_messages.find({"room_id": rid, "type": "emoji"}, {"_id": 0}))
        assert m and (m[-1].get("extra", m[-1]).get("code") == "1f602" or "1f602" in str(m[-1]))

    def test_react_paid(self, users):
        a, b = users
        rid = new_room(a, "chat")
        a.post(f"{API}/rooms/{rid}/enter", json={})
        before = _db.users.find_one({"user_id": b.me["user_id"]})["coins"]
        r = b.post(f"{API}/rooms/{rid}/react", json={"to_user_id": a.me["user_id"], "code": "1f339"})
        assert r.status_code == 200, r.text
        price = r.json()["price"]
        assert r.json()["coins"] == before - price
        assert _db.users.find_one({"user_id": b.me["user_id"]})["coins"] == before - price
        assert b.post(f"{API}/rooms/{rid}/react", json={"to_user_id": b.me["user_id"], "code": "1f339"}).status_code == 400
        assert b.post(f"{API}/rooms/{rid}/react", json={"to_user_id": a.me["user_id"], "code": "zzz"}).status_code == 400
        # insufficient
        _db.users.update_one({"user_id": b.me["user_id"]}, {"$set": {"coins": 0}})
        r = b.post(f"{API}/rooms/{rid}/react", json={"to_user_id": a.me["user_id"], "code": "2615"})
        assert r.status_code == 400 and "Coins" in r.json()["detail"]
        _db.users.update_one({"user_id": b.me["user_id"]}, {"$set": {"coins": 500}})

    def test_react_owner_free(self, owner, users):
        a = users[0]
        rid = new_room(a, "chat")
        before = _db.users.find_one({"email": OWNER["email"]})["coins"]
        r = owner.post(f"{API}/rooms/{rid}/react", json={"to_user_id": a.me["user_id"], "code": "1f48b"})
        assert r.status_code == 200
        assert _db.users.find_one({"email": OWNER["email"]})["coins"] == before


# ---- Singing queue reorder/remove ----
class TestQueue:
    def test_reorder_remove(self, users):
        a, b = users
        c = new_user("it8C")
        rid = new_room(a, "singing")
        for u in (a, b, c):
            assert u.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
        a.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0})
        songs = a.get(f"{API}/songs").json()
        assert len(songs) >= 3
        for u, sid in ((a, songs[0]["song_id"]), (b, songs[1]["song_id"]), (c, songs[2]["song_id"]), (b, songs[0]["song_id"])):
            r = u.post(f"{API}/rooms/{rid}/queue", json={"song_id": sid})
            assert r.status_code == 200, r.text
        room = a.get(f"{API}/rooms/{rid}/state").json()
        assert room["current_song"] and room["current_song"]["singer_id"] == a.me["user_id"]
        q = room["queue"]
        assert len(q) == 3
        ids = [x["id"] for x in q]
        # non-manager 403
        assert b.post(f"{API}/rooms/{rid}/queue/reorder", json={"ids": ids[::-1]}).status_code == 403
        # set mismatch 400
        assert a.post(f"{API}/rooms/{rid}/queue/reorder", json={"ids": ids[:2]}).status_code == 400
        assert a.post(f"{API}/rooms/{rid}/queue/reorder", json={"ids": ids[::-1]}).status_code == 200
        assert [x["id"] for x in a.get(f"{API}/rooms/{rid}/state").json()["queue"]] == ids[::-1]
        # c cannot remove b's item; b can remove own; host can remove any
        b_item = next(x for x in q if x["user_id"] == b.me["user_id"])
        c_item = next(x for x in q if x["user_id"] == c.me["user_id"])
        assert c.delete(f"{API}/rooms/{rid}/queue/{b_item['id']}").status_code == 403
        assert b.delete(f"{API}/rooms/{rid}/queue/{b_item['id']}").status_code == 200
        assert a.delete(f"{API}/rooms/{rid}/queue/{c_item['id']}").status_code == 200
        assert a.delete(f"{API}/rooms/{rid}/queue/nope").status_code == 404
        assert len(a.get(f"{API}/rooms/{rid}/state").json()["queue"]) == 1
        # auto advance
        assert a.post(f"{API}/rooms/{rid}/song/end").status_code == 200
        cur = a.get(f"{API}/rooms/{rid}/state").json()["current_song"]
        assert cur and cur["singer_id"] == b.me["user_id"]
