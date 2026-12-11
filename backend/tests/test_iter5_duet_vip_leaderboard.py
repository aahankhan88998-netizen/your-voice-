# Iteration 5: leaderboard, VIP 30-day expiry + cron sweep, duet covers, room re-entry reset
import os
import io
import time
import uuid
import wave
import struct
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from conftest import API, OWNER, login, new_user, new_room, track

load_dotenv("/app/backend/.env")
mdb = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
SECRET = os.environ["WEBHOOK_CRON_SECRET"]
SONG = "sample_chandni_raat"


def wav_bytes(secs=0.5, sr=8000):
    buf = io.BytesIO()
    w = wave.open(buf, "wb")
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
    w.writeframes(b"".join(struct.pack("<h", int(3000 * ((i // 20) % 2 * 2 - 1))) for i in range(int(secs * sr))))
    w.close()
    return buf.getvalue()


@pytest.fixture(scope="module")
def owner():
    return login(**OWNER)


@pytest.fixture(scope="module")
def ua():
    return new_user("dA")


@pytest.fixture(scope="module")
def ub():
    return new_user("dB")


@pytest.fixture(scope="module")
def room(ua):
    return new_room(ua, "chat", "TEST_iter5_room")


def cron(headers=None, body=None):
    return requests.post(f"{API}/cron/vip", headers=headers or {}, json=body if body is not None else {})


# ---------- leaderboard ----------
class TestLeaderboard:
    def test_invalid_params(self, ua):
        assert ua.get(f"{API}/leaderboard", params={"kind": "x", "period": "all"}).status_code == 400
        assert ua.get(f"{API}/leaderboard", params={"kind": "wealth", "period": "yearly"}).status_code == 400

    def test_requires_auth(self):
        assert requests.get(f"{API}/leaderboard").status_code == 401

    @pytest.mark.parametrize("kind", ["wealth", "charm"])
    @pytest.mark.parametrize("period", ["daily", "weekly", "all"])
    def test_shape(self, ua, kind, period):
        r = ua.get(f"{API}/leaderboard", params={"kind": kind, "period": period})
        assert r.status_code == 200, r.text
        rows = r.json()
        assert isinstance(rows, list) and len(rows) <= 20
        vals = [x["value"] for x in rows]
        assert vals == sorted(vals, reverse=True)
        for x in rows:
            assert "user_id" in x["user"] and "wealth_badge" in x["user"] and "charm_badge" in x["user"]

    def test_gift_shows_on_daily_boards(self, ua, ub, room):
        # ua (room owner) enters, ub enters, ua gifts ub with seeded gift
        gifts = ua.get(f"{API}/gifts").json()
        g = sorted(gifts, key=lambda x: x["price"])[0]
        assert ua.post(f"{API}/rooms/{room}/enter", json={}).status_code == 200
        assert ub.post(f"{API}/rooms/{room}/enter", json={}).status_code == 200
        r = ua.post(f"{API}/rooms/{room}/gift", json={"to_user_id": ub.me["user_id"], "gift_id": g["id"], "count": 1})
        assert r.status_code == 200, r.text
        log = mdb.gift_logs.find_one({"from_id": ua.me["user_id"], "to_id": ub.me["user_id"]})
        assert log and log["total"] == g["price"]
        for period in ("daily", "weekly"):
            w = ua.get(f"{API}/leaderboard", params={"kind": "wealth", "period": period}).json()
            c = ua.get(f"{API}/leaderboard", params={"kind": "charm", "period": period}).json()
            # may be outside top20 if others gifted lots; check via value if present
            wid = [x["user"]["user_id"] for x in w]
            cid = [x["user"]["user_id"] for x in c]
            if len(w) < 20:
                assert ua.me["user_id"] in wid
            if len(c) < 20:
                assert ub.me["user_id"] in cid


# ---------- VIP ----------
class TestVip:
    def test_cron_auth(self):
        assert cron().status_code == 401
        assert cron({"Authorization": "Bearer wrong"}).status_code == 401

    def test_cron_ok_and_duplicate(self):
        wid = f"TEST_{uuid.uuid4().hex}"
        h = {"Authorization": f"Bearer {SECRET}", "X-Webhook-Id": wid}
        r = cron(h)
        assert r.status_code == 200 and r.json().get("ok") is True and not r.json().get("duplicate")
        r2 = cron(h)
        assert r2.status_code == 200 and r2.json().get("duplicate") is True
        mdb.cron_runs.delete_one({"run_id": wid})

    def test_cron_no_body(self):
        # schedulers may POST with empty body; should not be 400 ideally
        r = requests.post(f"{API}/cron/vip", headers={"Authorization": f"Bearer {SECRET}", "X-Webhook-Id": f"TEST_{uuid.uuid4().hex}"})
        print("empty body status", r.status_code, r.text)
        assert r.status_code == 200

    def test_buy_renew_lower(self, owner):
        u = new_user("vip")
        owner.post(f"{API}/admin/users/{u.me['user_id']}/coins", json={"amount": 200000})
        t0 = time.time()
        r = u.post(f"{API}/vip/2/buy")
        assert r.status_code == 200, r.text
        exp1 = r.json()["vip_expires_at"]
        assert abs(exp1 - (t0 + 30 * 86400)) < 120
        assert r.json()["vip_level"] == 2 and r.json()["vip"] is True
        me = u.get(f"{API}/auth/me").json()
        assert me["vip_expires_at"] == exp1
        r = u.post(f"{API}/vip/2/buy")
        assert r.status_code == 200
        assert abs(r.json()["vip_expires_at"] - (exp1 + 30 * 86400)) < 5
        assert u.post(f"{API}/vip/1/buy").status_code == 400
        assert u.post(f"{API}/vip/99/buy").status_code == 404

    def test_sweep_reminder_and_expiry(self, owner):
        u = new_user("vsw")
        uid = u.me["user_id"]
        owner.post(f"{API}/admin/users/{uid}/coins", json={"amount": 50000})
        assert u.post(f"{API}/vip/1/buy").status_code == 200
        oid = mdb.users.find_one({"email": {"$in": [e.strip() for e in os.environ["OWNER_EMAILS"].split(",")]}}) or mdb.users.find_one({"role": "owner"})
        dm0 = mdb.dms.count_documents({"to_id": uid})
        mdb.users.update_one({"user_id": uid}, {"$set": {"vip_expires_at": time.time() + 0.5 * 86400}})
        h = lambda: {"Authorization": f"Bearer {SECRET}", "X-Webhook-Id": f"TEST_{uuid.uuid4().hex}"}
        assert cron(h()).status_code == 200
        time.sleep(3)
        assert mdb.dms.count_documents({"to_id": uid}) == dm0 + 1
        assert mdb.notifications.count_documents({"user_id": uid, "text": {"$regex": "expires in 1 day"}}) == 1
        assert cron(h()).status_code == 200
        time.sleep(3)
        assert mdb.dms.count_documents({"to_id": uid}) == dm0 + 1, "reminder must be sent once"
        # 3-day window
        mdb.users.update_one({"user_id": uid}, {"$set": {"vip_expires_at": time.time() + 2.5 * 86400, "vip_reminded": []}})
        cron(h()); time.sleep(3)
        assert mdb.notifications.count_documents({"user_id": uid, "text": {"$regex": "expires in 3 days"}}) == 1
        # expiry
        mdb.users.update_one({"user_id": uid}, {"$set": {"vip_expires_at": time.time() - 10, "equipped.frame": {"item_id": "vip1", "url": "x"}}})
        cron(h()); time.sleep(3)
        d = mdb.users.find_one({"user_id": uid})
        assert d["vip"] is False and d["vip_level"] == 0
        assert "frame" not in (d.get("equipped") or {})
        assert mdb.notifications.count_documents({"user_id": uid, "text": {"$regex": "VIP has expired"}}) == 1
        assert mdb.dms.find_one({"to_id": uid, "text": {"$regex": "khatam ho gaya"}})
        me = u.get(f"{API}/auth/me").json()
        assert me["vip"] is False and me["vip_level"] == 0
        # renew after expiry
        r = u.post(f"{API}/vip/1/buy")
        assert r.status_code == 200 and r.json()["vip_expires_at"] > time.time() + 29 * 86400


# ---------- duets ----------
class TestDuet:
    def test_duet_flow(self, ua, ub, owner):
        f = {"audio": ("a.mp3", wav_bytes(), "audio/mpeg")}
        r = ua.post(f"{API}/covers", data={"title": "TEST_duet", "kind": "duet_open", "draft": "true"}, files=f)
        assert r.status_code == 400  # missing song + stem
        r = ua.post(f"{API}/covers", data={"title": "TEST_duet", "kind": "duet_open", "song_id": SONG}, files=f)
        assert r.status_code == 400  # missing stem
        assert ua.post(f"{API}/covers", data={"title": "x", "kind": "bogus"}, files=f).status_code == 400
        r = ua.post(f"{API}/covers", data={"title": "TEST_duet", "kind": "duet_open", "song_id": SONG, "draft": "true", "duration": "3"},
                    files={"audio": ("a.mp3", wav_bytes(), "audio/mpeg"), "stem": ("s.wav", wav_bytes(), "audio/wav")})
        assert r.status_code == 200, r.text
        op = r.json()
        track("cover", op["cover_id"])
        assert op["draft"] is False and op["kind"] == "duet_open" and op["stem_url"].startswith("/api/files/") and op["duet_joins"] == 0
        lst = ub.get(f"{API}/duets").json()
        assert any(d["cover_id"] == op["cover_id"] for d in lst)
        g = ub.get(f"{API}/covers/{op['cover_id']}").json()
        assert g["song"]["song_id"] == SONG and g["user"]["user_id"] == ua.me["user_id"]
        assert ub.get(f"{API}{op['stem_url'][4:]}").status_code == 200
        # own join
        r = ua.post(f"{API}/covers", data={"title": "TEST_j", "kind": "duet", "duet_of": op["cover_id"]}, files=f)
        assert r.status_code == 400
        assert ub.post(f"{API}/covers", data={"title": "TEST_j", "kind": "duet", "duet_of": "nope"}, files=f).status_code == 404
        r = ub.post(f"{API}/covers", data={"title": "TEST_duet_full", "kind": "duet", "duet_of": op["cover_id"], "draft": "true"},
                    files={"audio": ("b.mp3", wav_bytes(), "audio/mpeg")})
        assert r.status_code == 200, r.text
        j = r.json()
        track("cover", j["cover_id"])
        assert j["partner_id"] == ua.me["user_id"] and j["song_id"] == SONG and j["duet_of"] == op["cover_id"]
        assert ub.get(f"{API}/covers/{op['cover_id']}").json()["duet_joins"] == 1
        n = ua.get(f"{API}/notifications").json()
        assert any(x["type"] == "duet" and x.get("ref") == j["cover_id"] for x in n)
        drafts = ub.get(f"{API}/covers", params={"drafts": "true"}).json()
        dj = next(x for x in drafts if x["cover_id"] == j["cover_id"])
        assert dj["partner"]["user_id"] == ua.me["user_id"]
        assert ub.post(f"{API}/covers/{j['cover_id']}/publish").status_code == 200
        feed = owner.get(f"{API}/covers").json()
        fj = next(x for x in feed if x["cover_id"] == j["cover_id"])
        assert fj["partner"]["user_id"] == ua.me["user_id"] and fj["user"]["user_id"] == ub.me["user_id"]
        # soft delete
        assert ub.delete(f"{API}/covers/{j['cover_id']}").status_code == 200
        assert ua.delete(f"{API}/covers/{op['cover_id']}").status_code == 200
        assert not any(d["cover_id"] == op["cover_id"] for d in ub.get(f"{API}/duets").json())


# ---------- room re-entry reset ----------
class TestRoomReset:
    def test_reset_on_reenter(self, owner):
        a = new_user("rA"); b = new_user("rB")
        rid = new_room(a, "chat", "TEST_iter5_reset")
        g = sorted(a.get(f"{API}/gifts").json(), key=lambda x: x["price"])[0]
        for s in (a, b, owner):
            assert s.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
        assert b.post(f"{API}/rooms/{rid}/chat", json={"text": "TEST_old_msg"}).status_code == 200
        r = b.post(f"{API}/rooms/{rid}/seat/take", json={"index": 3})
        assert r.json()["status"] == "requested"
        st = a.get(f"{API}/rooms/{rid}/state").json()
        req = next(x for x in st["requests"] if x["user_id"] == b.me["user_id"])
        assert a.post(f"{API}/rooms/{rid}/requests/{req['id']}/approve").status_code == 200

        def bseat():
            st = b.get(f"{API}/rooms/{rid}/state").json()
            return st, next((x for x in st["seats"] if x["user_id"] == b.me["user_id"]), None)
        assert owner.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": g["id"], "count": 2}).status_code == 200
        st, s = bseat()
        assert s and s["points"] == g["price"] * 2
        assert any(m.get("text") == "TEST_old_msg" for m in st["messages"])
        # seat/leave and re-take -> points 0
        assert b.post(f"{API}/rooms/{rid}/seat/leave").status_code == 200
        r = b.post(f"{API}/rooms/{rid}/seat/take", json={"index": 4})
        req = next(x for x in a.get(f"{API}/rooms/{rid}/state").json()["requests"] if x["user_id"] == b.me["user_id"])
        a.post(f"{API}/rooms/{rid}/requests/{req['id']}/approve")
        st, s = bseat()
        assert s and s["points"] == 0, s
        owner.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": g["id"], "count": 1})
        st, s = bseat()
        assert s["points"] == g["price"]
        # leave room and re-enter
        time.sleep(1.5)
        assert b.post(f"{API}/rooms/{rid}/leave").status_code == 200
        time.sleep(1.2)
        assert b.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
        st, s = bseat()
        assert s is None
        assert not any(m.get("text") == "TEST_old_msg" for m in st["messages"]), [m.get("text") for m in st["messages"]]
        # room staff a still sees old msg
        assert any(m.get("text") == "TEST_old_msg" for m in a.get(f"{API}/rooms/{rid}/state").json()["messages"])
        b.post(f"{API}/rooms/{rid}/seat/take", json={"index": 5})
        req = next(x for x in a.get(f"{API}/rooms/{rid}/state").json()["requests"] if x["user_id"] == b.me["user_id"])
        a.post(f"{API}/rooms/{rid}/requests/{req['id']}/approve")
        st, s = bseat()
        assert s and s["points"] == 0
        owner.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": g["id"], "count": 1})
        b.post(f"{API}/rooms/{rid}/chat", json={"text": "TEST_new_msg"})
        st, s = bseat()
        assert s["points"] == g["price"]
        assert any(m.get("text") == "TEST_new_msg" for m in st["messages"])
        owner.post(f"{API}/rooms/{rid}/leave")

    def test_reenter_without_leave_call(self, owner):
        # user closes app (no /leave) -> stale presence -> re-enter: old chat hidden
        a = new_user("rC"); b = new_user("rD")
        rid = new_room(a, "chat", "TEST_iter5_reset2")
        a.post(f"{API}/rooms/{rid}/enter", json={}); b.post(f"{API}/rooms/{rid}/enter", json={})
        b.post(f"{API}/rooms/{rid}/chat", json={"text": "TEST_old2"})
        time.sleep(1.5)
        assert b.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
        msgs = b.get(f"{API}/rooms/{rid}/state").json()["messages"]
        assert not any(m.get("text") == "TEST_old2" for m in msgs)
