# Iteration 3: developer panel, VIP, wealth/charm levels, welcome rewards, room chat/seat-point reset, invite validations
import copy
import io
import os
import time
import uuid
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from conftest import API, login, new_user, new_room, OWNER, track

load_dotenv("/app/backend/.env")
mdb = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
DEV_EMAIL = "aahankhan88998@gmail.com"
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


@pytest.fixture(scope="module")
def dev():
    u = mdb.users.find_one({"email": DEV_EMAIL})
    assert u, "official owner user missing"
    tok = f"test_session_dev_{uuid.uuid4().hex}"
    from datetime import datetime, timedelta, timezone
    mdb.user_sessions.insert_one({"user_id": u["user_id"], "session_token": tok,
                                  "expires_at": datetime.now(timezone.utc) + timedelta(hours=2), "created_at": datetime.now(timezone.utc)})
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {tok}"
    s.uid = u["user_id"]
    had_doc = mdb.app_settings.find_one({"key": "global"}) is not None
    orig = s.get(f"{API}/dev/settings").json()
    s.orig = orig
    yield s
    # restore settings
    body = {k: orig[k] for k in ("welcome_coins", "welcome_message", "welcome_frame", "welcome_entry", "vip_levels", "wealth_levels", "charm_levels", "recharge_packs", "reaction_price") if k in orig}
    r = s.put(f"{API}/dev/settings", json=body)
    print("restore settings", r.status_code)
    if not had_doc:
        mdb.app_settings.delete_one({"key": "global"})
    mdb.user_sessions.delete_one({"session_token": tok})


def put_settings(dev, **over):
    cur = dev.get(f"{API}/dev/settings").json()
    body = {k: copy.deepcopy(cur[k]) for k in ("welcome_coins", "welcome_message", "welcome_frame", "welcome_entry", "vip_levels", "wealth_levels", "charm_levels", "recharge_packs", "reaction_price") if k in cur}
    body.update(over)
    r = dev.put(f"{API}/dev/settings", json=body)
    assert r.status_code == 200, r.text
    return r.json()


# ---- developer access control ----
class TestDevAccess:
    def test_dev_get_ok(self, dev):
        r = dev.get(f"{API}/dev/settings")
        assert r.status_code == 200
        d = r.json()
        assert len(d["vip_levels"]) == 9 and "welcome_coins" in d

    def test_dev_me_flag(self, dev):
        assert dev.get(f"{API}/auth/me").json()["developer"] is True

    def test_owner_forbidden(self, owner):
        assert owner.get(f"{API}/dev/settings").status_code == 403
        assert owner.put(f"{API}/dev/settings", json={"welcome_coins": 1, "vip_levels": [], "wealth_levels": [], "charm_levels": []}).status_code == 403
        assert owner.post(f"{API}/dev/upload", files={"image": ("a.png", PNG, "image/png")}).status_code == 403
        assert owner.get(f"{API}/auth/me").json()["developer"] is False

    def test_admin_and_user_forbidden(self, owner):
        a = new_user("adm")
        assert owner.post(f"{API}/admin/users/{a.me['user_id']}/role", json={"role": "admin"}).status_code == 200
        u = new_user("nrm")
        for s in (a, u):
            assert s.get(f"{API}/dev/settings").status_code == 403
            assert s.post(f"{API}/dev/upload", files={"image": ("a.png", PNG, "image/png")}).status_code == 403

    def test_dev_upload(self, dev):
        r = dev.post(f"{API}/dev/upload", files={"image": ("a.png", PNG, "image/png")})
        assert r.status_code == 200, r.text
        assert r.json()["url"]

    def test_put_persists(self, dev):
        put_settings(dev, welcome_message="TEST_welcome_msg_x")
        assert dev.get(f"{API}/dev/settings").json()["welcome_message"] == "TEST_welcome_msg_x"
        doc = mdb.app_settings.find_one({"key": "global"})
        assert doc and doc["welcome_message"] == "TEST_welcome_msg_x"
        put_settings(dev, welcome_message=dev.orig["welcome_message"])


# ---- welcome rewards ----
class TestWelcome:
    def test_register_coins_and_dm(self, dev):
        u = new_user("wel")
        assert u.me["coins"] == dev.orig["welcome_coins"]
        inbox = u.get(f"{API}/inbox").json()
        assert any(c["user"]["user_id"] == dev.uid and c["last_text"] == dev.orig["welcome_message"] for c in inbox), inbox

    def test_welcome_frame_entry(self, dev):
        put_settings(dev, welcome_frame="https://example.com/TEST_f.png", welcome_entry="https://example.com/TEST_e.png")
        try:
            u = new_user("welfe")
            me = u.get(f"{API}/auth/me").json()
            assert me["frame"] == "https://example.com/TEST_f.png"
            assert me["entry"] == "https://example.com/TEST_e.png"
        finally:
            put_settings(dev, welcome_frame=dev.orig["welcome_frame"], welcome_entry=dev.orig["welcome_entry"])


# ---- VIP ----
class TestVip:
    def test_vip_buy(self, dev):
        vl = copy.deepcopy(dev.orig["vip_levels"])
        vl[0].update(price=1000, frame="https://example.com/TEST_vf.png", entry="https://example.com/TEST_ve.png",
                     card="https://example.com/TEST_vc.png", badge="https://example.com/TEST_vb.png")
        put_settings(dev, vip_levels=vl)
        try:
            u = new_user("vip")
            lv = u.get(f"{API}/vip/levels").json()
            assert len(lv) == 9 and lv[0]["price"] == 1000
            r = u.post(f"{API}/vip/1/buy")
            assert r.status_code == 200, r.text
            me = r.json()
            assert me["coins"] == u.me["coins"] - 1000
            assert me["vip_level"] == 1 and me["vip_badge"] == "https://example.com/TEST_vb.png"
            assert me["frame"] == "https://example.com/TEST_vf.png" and me["entry"] == "https://example.com/TEST_ve.png" and me["card"] == "https://example.com/TEST_vc.png"
            # iter5: buying the same active level now renews (+30 days)
            rn = u.post(f"{API}/vip/1/buy")
            assert rn.status_code == 200 and rn.json()["vip_expires_at"] > me["vip_expires_at"]
            pub = u.get(f"{API}/users/{u.me['user_id']}").json()
            assert pub.get("vip_level") == 1 or pub.get("user", {}).get("vip_level") == 1
            r9 = u.post(f"{API}/vip/9/buy")
            assert r9.status_code == 400 and "coins" in r9.text.lower()
            assert u.post(f"{API}/vip/10/buy").status_code == 404
        finally:
            put_settings(dev, vip_levels=dev.orig["vip_levels"])


def room_with(host, *guests):
    rid = new_room(host)
    for s in (host,) + guests:
        assert s.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    return rid


# ---- wealth / charm levels ----
class TestLevels:
    def test_wealth_reward_and_badges(self, dev):
        put_settings(dev, wealth_levels=[{"level": 1, "required": 100, "reward": 777, "badge": "https://example.com/TEST_w1.png"}],
                     charm_levels=[{"level": 1, "required": 100, "badge": "https://example.com/TEST_c1.png"}])
        try:
            a, b = new_user("wa"), new_user("wb")
            rid = room_with(a, b)
            c0 = a.me["coins"]
            r = a.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": "crown", "count": 1})
            assert r.status_code == 200, r.text
            assert r.json()["coins"] == c0 - 199 + 777
            pa = a.get(f"{API}/auth/me").json()
            assert pa["wealth_level"] == 1 and pa["wealth_badge"] == "https://example.com/TEST_w1.png"
            pb = b.get(f"{API}/auth/me").json()
            assert pb["charm_level"] == 1 and pb["charm_badge"] == "https://example.com/TEST_c1.png"
            # reward only once
            r = a.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": "crown", "count": 1})
            assert r.json()["coins"] == c0 - 199 * 2 + 777
        finally:
            put_settings(dev, wealth_levels=dev.orig["wealth_levels"], charm_levels=dev.orig["charm_levels"])

    def test_reward_not_granted_on_failed_gift(self, dev):
        put_settings(dev, wealth_levels=[{"level": 1, "required": 5500, "reward": 100, "badge": ""}])
        try:
            a, b = new_user("wx"), new_user("wy")
            rid = room_with(a, b)
            c0 = a.me["coins"]  # 5000
            r = a.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": "castle", "count": 2})  # 10400
            assert r.status_code == 400
            assert a.get(f"{API}/auth/me").json()["coins"] == c0, "wealth reward credited although gift failed (exploit)"
        finally:
            put_settings(dev, wealth_levels=dev.orig["wealth_levels"])


# ---- room chat reset & seat points reset ----
class TestRoomSession:
    def test_chat_reset(self):
        h, a = new_user("ch"), new_user("ca")
        rid = room_with(h, a)
        txt = f"TEST_old_{uuid.uuid4().hex[:6]}"
        assert a.post(f"{API}/rooms/{rid}/chat", json={"text": txt}).status_code == 200
        assert any(m.get("text") == txt for m in a.get(f"{API}/rooms/{rid}/state").json()["messages"])
        assert a.post(f"{API}/rooms/{rid}/leave").status_code == 200
        time.sleep(2.5)
        assert a.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
        msgs = a.get(f"{API}/rooms/{rid}/state").json()["messages"]
        assert not any(m.get("text") == txt for m in msgs), msgs
        new = f"TEST_new_{uuid.uuid4().hex[:6]}"
        a.post(f"{API}/rooms/{rid}/chat", json={"text": new})
        assert any(m.get("text") == new for m in a.get(f"{API}/rooms/{rid}/state").json()["messages"])
        # host who stayed still sees old chat
        assert any(m.get("text") == txt for m in h.get(f"{API}/rooms/{rid}/state").json()["messages"])

    def test_seat_points_reset(self):
        h, b, g = new_user("ph"), new_user("pb"), new_user("pg")
        rid = room_with(h, b, g)
        assert h.post(f"{API}/rooms/{rid}/invite", json={"user_id": b.me["user_id"], "index": 1}).status_code == 200
        assert b.post(f"{API}/rooms/{rid}/invite/accept").status_code == 200
        assert g.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": "heart", "count": 2}).status_code == 200
        seats = h.get(f"{API}/rooms/{rid}/state").json()["seats"]
        s1 = next(s for s in seats if s["user_id"] == b.me["user_id"])
        assert s1["points"] == 100
        b.post(f"{API}/rooms/{rid}/leave")
        b.post(f"{API}/rooms/{rid}/enter", json={})
        assert h.post(f"{API}/rooms/{rid}/invite", json={"user_id": b.me["user_id"], "index": 1}).status_code == 200
        assert b.post(f"{API}/rooms/{rid}/invite/accept").status_code == 200
        seats = h.get(f"{API}/rooms/{rid}/state").json()["seats"]
        s1 = next(s for s in seats if s["user_id"] == b.me["user_id"])
        assert s1["points"] == 0


# ---- invite validations ----
class TestInvite:
    def test_invite_validations(self):
        h, a = new_user("ih"), new_user("ia")
        out = new_user("io")
        rid = room_with(h, a)
        assert a.post(f"{API}/rooms/{rid}/invite/foobar").status_code == 400
        assert h.post(f"{API}/rooms/{rid}/seat/2/lock").json()["locked"] is True
        assert h.post(f"{API}/rooms/{rid}/invite", json={"user_id": a.me["user_id"], "index": 2}).status_code == 400
        assert h.post(f"{API}/rooms/{rid}/invite", json={"user_id": out.me["user_id"], "index": 3}).status_code == 400
        assert h.post(f"{API}/rooms/{rid}/invite", json={"user_id": a.me["user_id"], "index": 3}).status_code == 200
