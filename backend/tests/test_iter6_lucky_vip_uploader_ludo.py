# Iteration 6: me progress, user stats, notification type filters, lucky gifts (dev CRUD + sending), owner VIP send, uploader, ludo last_roll/last_move
import os
import time
import uuid
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from conftest import API, new_user, new_room, login, OWNER, track
from test_iter5_duet_vip_leaderboard import wav_bytes

load_dotenv("/app/backend/.env")
DB = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
DEV_EMAIL = "aahankhan88998@gmail.com"


@pytest.fixture(scope="module")
def owner():
    return login(**OWNER)


@pytest.fixture(scope="module")
def dev():
    u = DB.users.find_one({"email": DEV_EMAIL}, {"user_id": 1})
    if not u:
        pytest.skip("developer user missing")
    tok = "test_session_dev_" + uuid.uuid4().hex
    from datetime import datetime, timedelta, timezone
    DB.user_sessions.insert_one({"user_id": u["user_id"], "session_token": tok,
                                 "expires_at": datetime.now(timezone.utc) + timedelta(hours=2), "created_at": datetime.now(timezone.utc)})
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {tok}"
    yield s
    DB.user_sessions.delete_one({"session_token": tok})


@pytest.fixture(scope="module")
def lucky_ids():
    ids = []
    yield ids


@pytest.fixture(scope="module", autouse=True)
def cleanup_lucky(lucky_ids):
    yield
    # hard-remove only the lucky gifts this module created
    if lucky_ids:
        DB.lucky_gifts.delete_many({"gift_id": {"$in": lucky_ids}})


def seat_pair(owner, b):
    host = new_user("host6")
    rid = new_room(host, "chat", "TEST_iter6_room")
    assert host.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    assert owner.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    assert b.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    r = host.post(f"{API}/rooms/{rid}/invite", json={"user_id": b.me["user_id"], "index": 1})
    assert r.status_code == 200, r.text
    assert b.post(f"{API}/rooms/{rid}/invite/accept").status_code == 200
    assert host.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0}).status_code == 200
    seat_pair.host = host
    return rid


class TestMeAndUser:
    def test_me_progress(self):
        a = new_user("me6")
        r = a.get(f"{API}/auth/me")
        assert r.status_code == 200
        d = r.json()
        for k in ("wealth", "charm", "active"):
            assert k in d["progress"]
        assert "active_level" in d and "track_uploader" in d
        assert d["track_uploader"] is False
        assert d["progress"]["active"]["need"] >= 0

    def test_user_stats(self):
        a, b = new_user("st6a"), new_user("st6b")
        r = a.get(f"{API}/users/{b.me['user_id']}")
        assert r.status_code == 200
        d = r.json()
        assert d["visitors"] == 1 and d["likes"] == 0 and d["covers_count"] == 0
        # second visit same day doesn't increment
        assert a.get(f"{API}/users/{b.me['user_id']}").json()["visitors"] == 1


class TestNotifications:
    def test_types_filter_and_read(self):
        a, b = new_user("nt6a"), new_user("nt6b")
        a.post(f"{API}/users/{b.me['user_id']}/follow")
        a.get(f"{API}/users/{b.me['user_id']}")
        u = b.get(f"{API}/notifications/unread").json()
        assert u["by_type"].get("follow") == 1 and u["by_type"].get("visit") == 1
        lst = b.get(f"{API}/notifications", params={"types": "follow"}).json()
        assert len(lst) == 1 and lst[0]["type"] == "follow"
        assert b.post(f"{API}/notifications/read", params={"types": "follow"}).status_code == 200
        u2 = b.get(f"{API}/notifications/unread").json()
        assert "follow" not in u2["by_type"] and u2["by_type"].get("visit") == 1


class TestLuckyDev:
    def test_owner_forbidden(self, owner):
        assert owner.get(f"{API}/dev/lucky-gifts").status_code == 403
        assert owner.post(f"{API}/dev/lucky-gifts", data={"name": "x", "price": "5", "return_pct": "50"}).status_code == 403

    def test_crud(self, dev, owner, lucky_ids):
        r = dev.post(f"{API}/dev/lucky-gifts", data={"name": "TEST_lucky", "price": "10", "return_pct": "80"})
        assert r.status_code == 200, r.text
        g = r.json()
        lucky_ids.append(g["gift_id"])
        assert g["price"] == 10 and g["return_pct"] == 80
        assert any(x["gift_id"] == g["gift_id"] for x in dev.get(f"{API}/dev/lucky-gifts").json())
        pub = [x for x in owner.get(f"{API}/gifts/lucky").json() if x["id"] == g["gift_id"]]
        assert pub and "return_pct" not in pub[0] and pub[0]["lucky"] is True
        r = dev.patch(f"{API}/dev/lucky-gifts/{g['gift_id']}", json={"return_pct": 120, "price": 20})
        assert r.status_code == 200 and r.json()["return_pct"] == 120 and r.json()["price"] == 20
        assert dev.post(f"{API}/dev/lucky-gifts", data={"name": "TEST_bad", "price": "0", "return_pct": "50"}).status_code == 400
        assert dev.post(f"{API}/dev/lucky-gifts", data={"name": "TEST_bad", "price": "5", "return_pct": "600"}).status_code in (400, 422)
        assert dev.delete(f"{API}/dev/lucky-gifts/{g['gift_id']}").status_code == 200
        assert not any(x["id"] == g["gift_id"] for x in owner.get(f"{API}/gifts/lucky").json())
        assert dev.delete(f"{API}/dev/lucky-gifts/nonexist").status_code == 404


class TestLuckySend:
    def test_send_high_and_zero(self, dev, owner, lucky_ids):
        hi = dev.post(f"{API}/dev/lucky-gifts", data={"name": "TEST_hi", "price": "1", "return_pct": "500"}).json()
        zero = dev.post(f"{API}/dev/lucky-gifts", data={"name": "TEST_zero", "price": "1", "return_pct": "0"}).json()
        lucky_ids += [hi["gift_id"], zero["gift_id"]]
        b = new_user("lk6b")
        owner = new_user("rich6")  # TEST sender with many coins (avoid touching real owner stats)
        DB.users.update_one({"user_id": owner.me["user_id"]}, {"$set": {"coins": 1_000_000}})
        rid = seat_pair(owner, b)
        # count bounds
        assert owner.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": hi["gift_id"], "count": 10000}).status_code == 422
        r = owner.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": hi["gift_id"], "count": 200})
        assert r.status_code == 200, r.text
        lk = r.json()["lucky"]
        assert lk and lk["times"] > 0 and lk["coins"] == lk["times"] * 1 and lk["best"] in (1, 2, 5, 10, 50, 100, 500)
        r0 = owner.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": zero["gift_id"], "count": 200})
        assert r0.status_code == 200 and r0.json()["lucky"] is None
        # normal user: coins debited then credited
        c = new_user("lk6c")
        assert c.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
        before = c.get(f"{API}/auth/me").json()["coins"]
        r2 = c.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": hi["gift_id"], "count": 100})
        assert r2.status_code == 200
        won = (r2.json()["lucky"] or {}).get("coins", 0)
        assert r2.json()["coins"] == before - 100 + won
        st = owner.get(f"{API}/rooms/{rid}/state").json()
        msgs = st.get("messages", [])
        assert any(m.get("type") == "lucky" for m in msgs)
        gm = [m for m in msgs if m.get("type") == "gift"]
        assert gm and all("return_pct" not in (m.get("gift") or (m.get("extra") or {}).get("gift") or {}) for m in gm)
        assert "return_pct" not in str(gm)


class TestOwnerVipUploader:
    def test_vip_level(self, owner):
        a = new_user("vp6")
        admin = new_user("ad6")
        DB.users.update_one({"user_id": admin.me["user_id"]}, {"$set": {"role": "admin"}})
        assert admin.post(f"{API}/admin/users/{a.me['user_id']}/vip-level", json={"level": 3, "days": 10}).status_code == 403
        r = owner.post(f"{API}/admin/users/{a.me['user_id']}/vip-level", json={"level": 3, "days": 10})
        assert r.status_code == 200, r.text
        me = a.get(f"{API}/auth/me").json()
        assert me["vip_level"] == 3 and me["vip"] is True
        assert abs(me["vip_expires_at"] - (time.time() + 10 * 86400)) < 120
        assert DB.notifications.find_one({"user_id": a.me["user_id"], "type": "system", "text": {"$regex": "VIP 3"}})
        assert DB.dms.find_one({"to_id": a.me["user_id"]})
        assert owner.post(f"{API}/admin/users/{a.me['user_id']}/vip-level", json={"level": 10, "days": 10}).status_code == 422
        assert owner.post(f"{API}/admin/users/{a.me['user_id']}/vip-level", json={"level": 0, "days": 1}).status_code == 200
        me = a.get(f"{API}/auth/me").json()
        assert me["vip_level"] == 0 and me["vip"] is False

    def test_uploader(self, owner):
        a, n = new_user("up6"), new_user("nu6")
        admin = new_user("ad6b")
        DB.users.update_one({"user_id": admin.me["user_id"]}, {"$set": {"role": "admin"}})
        assert admin.post(f"{API}/admin/users/{a.me['user_id']}/uploader", json={"value": True}).status_code == 403
        files = {"audio": ("t.wav", wav_bytes(), "audio/wav")}
        assert n.post(f"{API}/songs", data={"title": "TEST_no"}, files=files).status_code == 403
        r = owner.post(f"{API}/admin/users/{a.me['user_id']}/uploader", json={"value": True})
        assert r.status_code == 200 and r.json()["track_uploader"] is True
        assert a.get(f"{API}/auth/me").json()["track_uploader"] is True
        r = a.post(f"{API}/songs", data={"title": "TEST_up6_song"}, files={"audio": ("t.wav", wav_bytes(), "audio/wav")})
        assert r.status_code == 200, r.text
        sid = r.json()["song_id"]
        try:
            assert a.delete(f"{API}/songs/{sid}").status_code == 403
            assert any(s["song_id"] == sid for s in a.get(f"{API}/songs").json())
        finally:
            assert owner.delete(f"{API}/songs/{sid}").status_code == 200
        owner.post(f"{API}/admin/users/{a.me['user_id']}/uploader", json={"value": False})
        assert a.get(f"{API}/auth/me").json()["track_uploader"] is False


class TestLudo:
    def test_roll_move_counters(self, owner):
        b = new_user("ld6")
        rid = seat_pair(new_user("vw6"), b)
        owner = seat_pair.host
        r = owner.post(f"{API}/rooms/{rid}/ludo/start")
        assert r.status_code == 200, r.text
        last_n, moved = 0, False
        for _ in range(60):
            g = owner.get(f"{API}/rooms/{rid}/state").json()["ludo"]
            p = g["players"][g["turn"]]
            s = owner if p["user_id"] != b.me["user_id"] else b
            rr = s.post(f"{API}/rooms/{rid}/ludo/roll")
            assert rr.status_code == 200, rr.text
            g = rr.json()
            assert g["last_roll"]["n"] == last_n + 1 and 1 <= g["last_roll"]["value"] <= 6
            last_n = g["last_roll"]["n"]
            if g["rolled"]:
                toks = g["players"][g["turn"]]["tokens"]
                t = next(i for i, x in enumerate(toks) if (x == -1 and g["dice"] == 6) or (x >= 0 and x + g["dice"] <= 56))
                mv = s.post(f"{API}/rooms/{rid}/ludo/move", json={"token": t})
                assert mv.status_code == 200, mv.text
                lm = mv.json()["last_move"]
                assert lm["token"] == t and lm["n"] >= 1 and lm["steps"] in (1, g["dice"])
                moved = True
                break
        owner.post(f"{API}/rooms/{rid}/ludo/end")
        assert moved, "no movable roll in 60 tries"
