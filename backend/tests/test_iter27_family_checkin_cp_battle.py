# Iteration 27: battle room listing, family edit/covers/ranking/rooms/invite, random daily check-in, CP pair-level hide
import io, os, struct, time, uuid, wave
import pytest
import requests
from pymongo import MongoClient

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
mongo = MongoClient(os.environ.get("MONGO_URL"))[os.environ.get("DB_NAME")]

USERS, FAMS, ROOMS = [], [], []

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8ffff3f0005fe02fea7d6a4a30000000049454e44ae426082")


def wav_bytes():
    b = io.BytesIO()
    w = wave.open(b, "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
    w.writeframes(b"".join(struct.pack("<h", 0) for _ in range(8000))); w.close()
    return b.getvalue()


def login(email, pw):
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": email, "password": pw})
    if r.status_code != 200:
        pytest.skip(f"login failed {email}")
    s.uid = s.get(f"{API}/auth/me").json()["user_id"]
    return s


def register(tag="u"):
    s = requests.Session()
    r = s.post(f"{API}/auth/register", json={"email": f"test_i27_{tag}_{uuid.uuid4().hex[:6]}@test.com", "password": "Test@1234", "name": f"TEST_i27_{tag}"})
    assert r.status_code in (200, 201), r.text
    me = s.get(f"{API}/auth/me").json()
    s.uid, s.did = me["user_id"], me["display_id"]
    USERS.append(s.uid)
    return s


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    mongo.families.delete_many({"family_id": {"$in": FAMS}})
    mongo.family_checkins.delete_many({"family_id": {"$in": FAMS}})
    mongo.family_invites.delete_many({"family_id": {"$in": FAMS}})
    mongo.rooms.delete_many({"room_id": {"$in": ROOMS}})
    mongo.covers.delete_many({"user_id": {"$in": USERS}})
    mongo.checkins.delete_many({"user_id": {"$in": USERS}})
    mongo.couples.delete_many({"users": {"$in": USERS}})
    mongo.couple_requests.delete_many({"$or": [{"from_id": {"$in": USERS}}, {"to_id": {"$in": USERS}}]})
    mongo.cp_comments.delete_many({"pair": {"$regex": "|".join(USERS)}})
    mongo.users.delete_many({"user_id": {"$in": USERS}})


@pytest.fixture(scope="module")
def fam_setup():
    a, b, c = register("a"), register("b"), register("c")
    r = a.post(f"{API}/families", json={"name": "TEST_Fam27", "slogan": "s"})
    assert r.status_code == 200, r.text
    fid = r.json()["family_id"]; FAMS.append(fid)
    return a, b, c, fid


# ---- battle room listed (RoomCard bug) ----
def test_battle_room_in_list(fam_setup):
    a, b, c, fid = fam_setup
    r = b.post(f"{API}/rooms", json={"name": "TEST_Battle27", "mode": "battle"})
    assert r.status_code == 200, r.text
    ROOMS.append(r.json()["room_id"])
    lst = b.get(f"{API}/rooms").json()
    lst = lst if isinstance(lst, list) else lst.get("rooms", [])
    assert any(x["room_id"] == ROOMS[0] and x["mode"] == "battle" for x in lst)


# ---- family invite ----
def test_invite_flow(fam_setup):
    a, b, c, fid = fam_setup
    assert c.post(f"{API}/families/{fid}/invite", json={"user_ids": [b.uid]}).status_code == 403
    r = a.post(f"{API}/families/{fid}/invite", json={"user_ids": [b.uid, b.uid, "nope"]})
    assert r.status_code == 200 and r.json()["sent"] == 1
    assert a.post(f"{API}/families/{fid}/invite", json={"user_ids": [b.uid]}).json()["sent"] == 0
    inv = b.get(f"{API}/family-invites").json()
    mine = [i for i in inv if i["family"]["family_id"] == fid]
    assert len(mine) == 1 and mine[0]["from"]["user_id"] == a.uid
    r = b.post(f"{API}/family-invites/{mine[0]['id']}/accept")
    assert r.status_code == 200 and r.json()["family_id"] == fid
    f = a.get(f"{API}/families/{fid}").json()
    assert b.uid in [m["user_id"] for m in f["members"]]
    assert b.post(f"{API}/family-invites/{mine[0]['id']}/accept").status_code == 404


def test_invite_accept_already_in_family_and_decline(fam_setup):
    a, b, c, fid = fam_setup
    d = register("d")
    a.post(f"{API}/families/{fid}/invite", json={"user_ids": [c.uid, d.uid]})
    r = c.post(f"{API}/families", json={"name": "TEST_Fam27c"}); FAMS.append(r.json()["family_id"])
    ic = [i for i in c.get(f"{API}/family-invites").json() if i["family"]["family_id"] == fid][0]
    assert c.post(f"{API}/family-invites/{ic['id']}/accept").status_code == 400
    idd = [i for i in d.get(f"{API}/family-invites").json() if i["family"]["family_id"] == fid][0]
    assert d.post(f"{API}/family-invites/{idd['id']}/decline").status_code == 200
    assert not [i for i in d.get(f"{API}/family-invites").json() if i["family"]["family_id"] == fid]
    assert d.uid not in [m["user_id"] for m in a.get(f"{API}/families/{fid}").json()["members"]]


# ---- family edit ----
def test_family_edit(fam_setup):
    a, b, c, fid = fam_setup
    assert b.post(f"{API}/families/{fid}/edit", data={"name": "TEST_hack"}).status_code == 403
    assert c.post(f"{API}/families/{fid}/edit", data={"name": "TEST_hack"}).status_code == 403
    assert a.post(f"{API}/families/{fid}/edit", data={"name": "x"}).status_code == 400
    r = a.post(f"{API}/families/{fid}/edit", data={"name": "TEST_Fam27x", "slogan": "TEST slogan", "announcement": "TEST ann"},
               files={"avatar": ("a.png", PNG, "image/png")})
    assert r.status_code == 200, r.text
    f = b.get(f"{API}/families/{fid}").json()
    assert f["name"] == "TEST_Fam27x" and f["slogan"] == "TEST slogan" and f["announcement"] == "TEST ann" and f["avatar"]
    assert a.get(f"{BASE_URL}{f['avatar']}" if f["avatar"].startswith("/") else f["avatar"]).status_code == 200
    # co-captain may edit
    a.post(f"{API}/families/{fid}/cocaptain/{b.uid}")
    assert b.post(f"{API}/families/{fid}/edit", data={"slogan": "TEST cc"}).status_code == 200
    assert a.get(f"{API}/families/{fid}").json()["slogan"] == "TEST cc"


# ---- family covers / rooms ----
def test_family_covers_rooms(fam_setup):
    a, b, c, fid = fam_setup
    r = b.post(f"{API}/covers", data={"title": "TEST_cov27", "duration": "1"}, files={"audio": ("c.wav", wav_bytes(), "audio/wav")})
    assert r.status_code == 200, r.text
    r2 = b.post(f"{API}/covers", data={"title": "TEST_draft27", "draft": "true", "duration": "1"}, files={"audio": ("c.wav", wav_bytes(), "audio/wav")})
    assert r2.status_code == 200
    c.post(f"{API}/covers", data={"title": "TEST_outsider", "duration": "1"}, files={"audio": ("c.wav", wav_bytes(), "audio/wav")})
    cov = c.get(f"{API}/families/{fid}/covers").json()
    titles = [x["title"] for x in cov]
    assert "TEST_cov27" in titles and "TEST_draft27" not in titles and "TEST_outsider" not in titles
    item = [x for x in cov if x["title"] == "TEST_cov27"][0]
    assert item["audio_url"] and item["user"]["user_id"] == b.uid and "_id" not in item
    rooms = a.get(f"{API}/families/{fid}/rooms").json()
    assert [x["room_id"] for x in rooms] == ROOMS[:1] and rooms[0]["mode"] == "battle"


# ---- family check-in ranking ----
def test_family_checkin_ranking(fam_setup):
    a, b, c, fid = fam_setup
    assert a.post(f"{API}/families/{fid}/checkin").status_code == 200
    time.sleep(0.3)
    assert b.post(f"{API}/families/{fid}/checkin").status_code == 200
    today = a.get(f"{API}/families/{fid}/checkin-ranking", params={"scope": "today"}).json()
    assert [r["user"]["user_id"] for r in today] == [a.uid, b.uid] and today[0]["rank"] == 1
    # give b two extra past days
    for d in ("2026-01-01", "2026-01-02"):
        mongo.family_checkins.insert_one({"family_id": fid, "user_id": b.uid, "day": d, "ts": 1})
    al = a.get(f"{API}/families/{fid}/checkin-ranking", params={"scope": "all"}).json()
    assert al[0]["user"]["user_id"] == b.uid and al[0]["days"] == 3 and al[1]["days"] == 1


# ---- random daily check-in ----
def test_daily_checkin_random():
    u = register("ck")
    kinds = {}
    for _ in range(40):
        r = u.post(f"{API}/checkin")
        assert r.status_code == 200, r.text
        rw = r.json()["reward"]
        assert rw["kind"] in ("none", "coins", "frame", "card", "entry"), rw
        kinds[rw["kind"]] = kinds.get(rw["kind"], 0) + 1
        if rw["kind"] == "coins":
            assert r.json()["coins"] in (50, 100, 200, 500)
        if rw["kind"] == "entry":
            assert rw["item_id"] in ("ventry1", "ventry2", "ventry3", "ventry4") and rw["days"] == 3
            doc = mongo.users.find_one({"user_id": u.uid})
            assert doc["video_entries"][rw["item_id"]] > time.time() + 2 * 86400
            assert doc.get("video_entry_on")
        assert u.post(f"{API}/checkin").status_code == 400
        mongo.checkins.delete_many({"user_id": u.uid})
    print("reward distribution", kinds)
    assert "vip" not in kinds and len(kinds) >= 3


# ---- CP pair-level hide ----
def test_cp_pair_hide():
    a, b = register("cpa"), register("cpb")
    o = login("owner@ktvroom.com", "Owner@123")
    r = a.post(f"{API}/cp/request/{b.uid}"); assert r.status_code == 200, r.text
    assert b.post(f"{API}/cp/{r.json()['id']}/accept").status_code == 200
    assert o.get(f"{API}/cp-comments/{a.uid}").status_code == 200
    assert b.post(f"{API}/cp/hide", json={"hidden": True}).status_code == 200
    for uid in (a.uid, b.uid):
        v = o.get(f"{API}/cp/user/{uid}").json()
        assert v["partner"] is None and v["hidden"] is True
        assert o.get(f"{API}/cp-comments/{uid}").status_code == 404
        assert o.post(f"{API}/cp-comments/{uid}", json={"text": "hi"}).status_code == 404
    assert a.get(f"{API}/cp/user/{a.uid}").json()["partner"]["user_id"] == b.uid
    assert a.get(f"{API}/cp-comments/{b.uid}").status_code == 200
    pub = o.get(f"{API}/users/{a.uid}").json()
    print("public cp_partner_id leak:", pub.get("cp_partner_id") if isinstance(pub, dict) else None)
    b.post(f"{API}/cp/hide", json={"hidden": False})
    assert o.get(f"{API}/cp/user/{a.uid}").json()["partner"]["user_id"] == b.uid
