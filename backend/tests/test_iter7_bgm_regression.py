# Iteration 7: BGM developer CRUD + public list, regression smoke (rooms list, chat, gift)
import os
import uuid
import pytest
import requests
from datetime import datetime, timedelta, timezone
from pymongo import MongoClient
from dotenv import load_dotenv
from conftest import API, new_user, new_room, login, OWNER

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
    DB.user_sessions.insert_one({"user_id": u["user_id"], "session_token": tok,
                                 "expires_at": datetime.now(timezone.utc) + timedelta(hours=2), "created_at": datetime.now(timezone.utc)})
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {tok}"
    yield s
    DB.user_sessions.delete_one({"session_token": tok})


@pytest.fixture(scope="module")
def mp3(owner):
    r = owner.get(f"{API}/songs/sample_safar/audio", stream=True)
    assert r.status_code == 200
    return r.content[:300000]


# ---- BGM ----
class TestBgm:
    def test_owner_non_dev_403(self, owner, mp3):
        r = owner.post(f"{API}/dev/bgm", data={"name": "TEST_x"}, files={"audio": ("a.mp3", mp3, "audio/mpeg")})
        assert r.status_code == 403
        assert owner.delete(f"{API}/dev/bgm/whatever").status_code == 403

    def test_bgm_requires_auth(self):
        assert requests.get(f"{API}/bgm").status_code == 401

    def test_dev_add_list_delete(self, dev, owner, mp3):
        r = dev.post(f"{API}/dev/bgm", data={"name": "TEST_bgm_api"}, files={"audio": ("a.mp3", mp3, "audio/mpeg")})
        assert r.status_code == 200, r.text
        b = r.json()
        assert b["name"] == "TEST_bgm_api" and b["audio_url"].startswith("/api/files/") and "_id" not in b
        try:
            lst = owner.get(f"{API}/bgm").json()
            assert any(x["bgm_id"] == b["bgm_id"] for x in lst)
            f = owner.get(f"{API.rsplit('/api', 1)[0]}{b['audio_url']}")
            assert f.status_code == 200 and len(f.content) == len(mp3)
            u = new_user("bgmu")
            assert u.get(f"{API}/bgm").status_code == 200
        finally:
            assert dev.delete(f"{API}/dev/bgm/{b['bgm_id']}").status_code == 200
        assert not any(x["bgm_id"] == b["bgm_id"] for x in owner.get(f"{API}/bgm").json())
        assert dev.delete(f"{API}/dev/bgm/nonexist").status_code == 404
        DB.bgm.delete_one({"bgm_id": b["bgm_id"]})

    def test_dev_add_blank_name_400(self, dev, mp3):
        r = dev.post(f"{API}/dev/bgm", data={"name": "   "}, files={"audio": ("a.mp3", mp3, "audio/mpeg")})
        assert r.status_code == 400

    def test_dev_add_non_audio_rejected(self, dev):
        r = dev.post(f"{API}/dev/bgm", data={"name": "TEST_bad"}, files={"audio": ("a.txt", b"hello", "text/plain")})
        assert r.status_code == 400, r.text


# ---- regression smoke ----
class TestRegression:
    def test_rooms_list(self, owner):
        r = owner.get(f"{API}/rooms")
        assert r.status_code == 200 and isinstance(r.json(), list)

    def test_enter_chat_gift(self, owner):
        host = new_user("rg7")
        rid = new_room(host)
        assert host.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
        assert owner.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
        assert host.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0}).status_code == 200
        assert owner.post(f"{API}/rooms/{rid}/chat", json={"text": "TEST_hi7"}).status_code == 200
        gifts = owner.get(f"{API}/gifts").json()
        g = gifts[0] if isinstance(gifts, list) else gifts["gifts"][0]
        gid = g.get("id") or g.get("gift_id")
        r = owner.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": host.me["user_id"], "gift_id": gid, "count": 1})
        assert r.status_code == 200, r.text
        msgs = owner.get(f"{API}/rooms/{rid}/state").json()
        assert "TEST_hi7" in str(msgs)
