# Iter24: group fixes (blank name, kick), group media, group inbox unread, random daily check-in rewards
import io
import os
import time
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from .conftest import API, new_user

load_dotenv("/app/backend/.env")
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
GROUPS = []
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8ffff3f0005fe02fea7d6a00000000049454e44ae426082")


def mk_group(s, name="TEST_grp24"):
    r = s.post(f"{API}/groups", json={"name": name, "category": "Games", "description": "TEST"})
    assert r.status_code == 200, r.text
    g = r.json()
    GROUPS.append(g["group_id"])
    return g


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    db.group_msgs.delete_many({"group_id": {"$in": GROUPS}})
    db.group_invites.delete_many({"group_id": {"$in": GROUPS}})
    db.groups.delete_many({"group_id": {"$in": GROUPS}})


@pytest.fixture(scope="module")
def trio():
    return new_user("ma"), new_user("mb"), new_user("mc")


@pytest.fixture(scope="module")
def grp(trio):
    a, b, _ = trio
    g = mk_group(a)
    assert b.post(f"{API}/groups/{g['group_id']}/join").status_code == 200
    return g


# ---- iteration_23 fixes
class TestFixes:
    def test_blank_name_400(self, trio):
        r = trio[0].post(f"{API}/groups", json={"name": "   "})
        assert r.status_code == 400, r.text

    def test_kick_non_member_404_and_system_msg(self, trio):
        a, b, c = trio
        g = mk_group(a, "TEST_kick24")
        gid = g["group_id"]
        assert a.post(f"{API}/groups/{gid}/kick/{c.me['user_id']}").status_code == 404
        assert b.post(f"{API}/groups/{gid}/join").status_code == 200
        assert b.post(f"{API}/groups/{gid}/kick/{a.me['user_id']}").status_code == 403
        r = a.post(f"{API}/groups/{gid}/kick/{b.me['user_id']}")
        assert r.status_code == 200
        msgs = a.get(f"{API}/groups/{gid}/messages").json()
        assert any(m["type"] == "system" and "removed" in m["text"] and b.me["name"] in m["text"] for m in msgs)
        assert b.get(f"{API}/groups/{gid}/messages").status_code == 403


# ---- media
class TestMedia:
    def test_image_upload(self, trio, grp):
        a = trio[0]
        r = a.post(f"{API}/groups/{grp['group_id']}/media", data={"kind": "image"}, files={"file": ("t.png", PNG, "image/png")})
        assert r.status_code == 200, r.text
        msgs = a.get(f"{API}/groups/{grp['group_id']}/messages").json()
        m = [m for m in msgs if m["type"] == "media"][-1]
        assert m["media_type"] == "image" and m["media_url"].startswith("/api/files/")
        f = a.get(f"{API.rsplit('/api', 1)[0]}{m['media_url']}")
        assert f.status_code == 200 and f.content == PNG

    def test_audio_upload(self, trio, grp):
        b = trio[1]
        r = b.post(f"{API}/groups/{grp['group_id']}/media", data={"kind": "audio"}, files={"file": ("v.webm", b"\x1aE\xdf\xa3fake", "audio/webm")})
        assert r.status_code == 200, r.text
        msgs = b.get(f"{API}/groups/{grp['group_id']}/messages").json()
        m = [m for m in msgs if m["type"] == "media"][-1]
        assert m["media_type"] == "audio" and m["user"]["user_id"] == b.me["user_id"]

    def test_media_validation(self, trio, grp):
        a, _, c = trio
        gid = grp["group_id"]
        assert c.post(f"{API}/groups/{gid}/media", data={"kind": "image"}, files={"file": ("t.png", PNG, "image/png")}).status_code == 403
        assert a.post(f"{API}/groups/{gid}/media", data={"kind": "video"}, files={"file": ("t.png", PNG, "image/png")}).status_code == 400
        assert a.post(f"{API}/groups/{gid}/media", data={"kind": "image"}, files={"file": ("t.txt", b"hi", "text/plain")}).status_code == 400
        assert a.post(f"{API}/groups/{gid}/media", data={"kind": "audio"}, files={"file": ("t.png", PNG, "image/png")}).status_code == 400

    def test_emoji_text(self, trio, grp):
        a = trio[0]
        r = a.post(f"{API}/groups/{grp['group_id']}/messages", json={"text": "[[e3d:fire]]"})
        assert r.status_code == 200, r.text
        msgs = a.get(f"{API}/groups/{grp['group_id']}/messages").json()
        assert msgs[-1]["text"] == "[[e3d:fire]]"


# ---- inbox
class TestGroupInbox:
    def test_unread_and_reset(self, trio):
        a, b, c = trio
        g = mk_group(a, "TEST_inbox24")
        gid = g["group_id"]
        b.post(f"{API}/groups/{gid}/join")
        b.get(f"{API}/groups/{gid}/messages")
        time.sleep(0.05)
        for t in ("one", "two", "three"):
            assert a.post(f"{API}/groups/{gid}/messages", json={"text": t}).status_code == 200
        inbox = b.get(f"{API}/group-inbox").json()
        row = next(r for r in inbox if r["group_id"] == gid)
        assert row["unread"] == 3 and row["display_id"] == g["display_id"] and row["last_text"] == "three"
        mine = next(r for r in a.get(f"{API}/group-inbox").json() if r["group_id"] == gid)
        assert mine["unread"] == 0  # own msgs + system msgs not counted
        b.get(f"{API}/groups/{gid}/messages")
        row = next(r for r in b.get(f"{API}/group-inbox").json() if r["group_id"] == gid)
        assert row["unread"] == 0
        assert not [r for r in c.get(f"{API}/group-inbox").json() if r["group_id"] == gid]


# ---- checkin
class TestCheckin:
    def test_rewards_distribution_and_effects(self):
        u = new_user("ck")
        uid = u.me["user_id"]
        kinds = {}
        try:
            for i in range(40):
                before = db.users.find_one({"user_id": uid})
                r = u.post(f"{API}/checkin")
                assert r.status_code == 200, r.text
                d = r.json()
                rw = d["reward"]
                kinds[rw["kind"]] = kinds.get(rw["kind"], 0) + 1
                after = db.users.find_one({"user_id": uid})
                assert after.get("active_exp", 0) - before.get("active_exp", 0) == 20
                if rw["kind"] == "coins":
                    assert rw["coins"] in (50, 100, 200, 500) and after["coins"] - before["coins"] == rw["coins"] and d["coins"] == rw["coins"]
                elif rw["kind"] in ("frame", "card"):
                    assert rw["item_id"] in after.get("owned", []) and rw["item_id"] not in before.get("owned", [])
                    if not (before.get("equipped") or {}).get(rw["kind"]):
                        assert after["equipped"][rw["kind"]]["item_id"] == rw["item_id"]
                elif rw["kind"] == "vip":
                    assert rw["level"] == 1 and rw["days"] == 3
                    assert after.get("vip_level") == 1 and after.get("vip_expires_at", 0) > time.time() + 2.9 * 86400
                    assert not (before.get("vip_level") and before.get("vip_expires_at", 0) > time.time()), "VIP granted while already VIP"
                else:
                    assert rw["kind"] == "none" and after["coins"] == before["coins"]
                assert u.post(f"{API}/checkin").status_code == 400
                db.checkins.delete_many({"user_id": uid})
            print("kinds", kinds)
            assert len(kinds) >= 3
        finally:
            db.checkins.delete_many({"user_id": uid})

    def test_vip_user_never_gets_vip(self):
        u = new_user("ckv")
        uid = u.me["user_id"]
        db.users.update_one({"user_id": uid}, {"$set": {"vip": True, "vip_level": 5, "vip_expires_at": time.time() + 10 * 86400}})
        try:
            for _ in range(25):
                rw = u.post(f"{API}/checkin").json()["reward"]
                assert rw["kind"] != "vip"
                db.checkins.delete_many({"user_id": uid})
            assert db.users.find_one({"user_id": uid})["vip_level"] == 5
        finally:
            db.checkins.delete_many({"user_id": uid})

    def test_frame_card_items_awarded(self):
        ids = []
        for t in ("frame", "card"):
            iid = "test_ck_" + t + os.urandom(4).hex()
            db.store_items.insert_one({"item_id": iid, "type": t, "name": "TEST_" + t, "price": 1, "image": "/x.png", "created_at": "2026"})
            ids.append(iid)
        u = new_user("ckf")
        uid = u.me["user_id"]
        got = set()
        try:
            for _ in range(40):
                rw = u.post(f"{API}/checkin").json()["reward"]
                db.checkins.delete_many({"user_id": uid})
                if rw["kind"] in ("frame", "card"):
                    assert rw["item_id"] in ids and rw["kind"] not in got  # not-owned only
                    got.add(rw["kind"])
            me = db.users.find_one({"user_id": uid})
            for k in got:
                assert me["equipped"][k]["item_id"] in ids
            print("got", got)
            assert got
        finally:
            db.checkins.delete_many({"user_id": uid})
            db.store_items.delete_many({"item_id": {"$in": ids}})
