# Premium video entry effects (store, 30 days, coins) + room enter video_entry message
import os
import time
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from .conftest import API, OWNER, login, new_user, track

load_dotenv("/app/backend/.env")
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
PRICES = {"ventry1": 500000, "ventry2": 800000, "ventry3": 8000000, "ventry4": 4000000}
DAY = 86400


def set_coins(s, n):
    db.users.update_one({"user_id": s.me["user_id"]}, {"$set": {"coins": n}})


def coins(s):
    return db.users.find_one({"user_id": s.me["user_id"]})["coins"]


# ---- listing
class TestList:
    def test_list_fresh_user(self):
        s = new_user("ve")
        r = s.get(f"{API}/entry-effects")
        assert r.status_code == 200
        d = r.json()
        assert [i["id"] for i in d["items"]] == ["ventry1", "ventry2", "ventry3", "ventry4"]
        for i in d["items"]:
            assert i["price"] == PRICES[i["id"]]
            assert i["days"] == 30
            assert i["expires_at"] is None
            assert i["video"].startswith("/ventry/") and i["video"].endswith(".mp4")
        assert d["equipped"] is None

    def test_unauth(self):
        assert requests.get(f"{API}/entry-effects").status_code in (401, 403)

    def test_videos_reachable(self):
        s = new_user("ve")
        for i in s.get(f"{API}/entry-effects").json()["items"]:
            r = requests.get(API[:-4] + i["video"], headers={"Range": "bytes=0-100"}, timeout=20)
            assert r.status_code in (200, 206), i["video"]


# ---- buy / equip / unequip
class TestBuy:
    def test_insufficient(self):
        s = new_user("ve")
        set_coins(s, 499_999)
        r = s.post(f"{API}/entry-effects/ventry1/buy")
        assert r.status_code == 400 and "Not enough coins" in r.text
        assert coins(s) == 499_999
        assert s.get(f"{API}/entry-effects").json()["items"][0]["expires_at"] is None

    def test_not_found(self):
        s = new_user("ve")
        assert s.post(f"{API}/entry-effects/nope/buy").status_code == 404

    def test_buy_renew_equip_flow(self):
        s = new_user("ve")
        set_coins(s, 2_000_000)
        r = s.post(f"{API}/entry-effects/ventry1/buy")
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["equipped"] == "ventry1"
        assert d["coins"] == 1_500_000 and coins(s) == 1_500_000
        exp1 = next(i for i in d["items"] if i["id"] == "ventry1")["expires_at"]
        assert abs(exp1 - (time.time() + 30 * DAY)) < 120
        # renew extends from current expiry
        d = s.post(f"{API}/entry-effects/ventry1/buy").json()
        exp2 = next(i for i in d["items"] if i["id"] == "ventry1")["expires_at"]
        assert abs(exp2 - (exp1 + 30 * DAY)) < 5
        assert coins(s) == 1_000_000
        # buy second auto-equips
        d = s.post(f"{API}/entry-effects/ventry2/buy").json()
        assert d["equipped"] == "ventry2" and coins(s) == 200_000
        # equip first back
        r = s.post(f"{API}/entry-effects/ventry1/equip")
        assert r.status_code == 200 and r.json()["equipped"] == "ventry1"
        # equip unowned -> 403
        assert s.post(f"{API}/entry-effects/ventry3/equip").status_code == 403
        # insufficient for ventry3
        assert s.post(f"{API}/entry-effects/ventry3/buy").status_code == 400
        assert coins(s) == 200_000
        # unequip
        r = s.post(f"{API}/entry-effects/unequip")
        assert r.status_code == 200 and r.json()["equipped"] is None
        assert s.get(f"{API}/entry-effects").json()["equipped"] is None

    def test_expired_not_equippable(self):
        s = new_user("ve")
        db.users.update_one({"user_id": s.me["user_id"]}, {"$set": {"video_entries": {"ventry4": time.time() - 10}, "video_entry_on": "ventry4"}})
        d = s.get(f"{API}/entry-effects").json()
        assert d["equipped"] is None
        assert next(i for i in d["items"] if i["id"] == "ventry4")["expires_at"] is None
        assert s.post(f"{API}/entry-effects/ventry4/equip").status_code == 403

    def test_owner_free(self):
        o = login(**OWNER)
        before = db.users.find_one({"user_id": o.me["user_id"]}, {"_id": 0, "coins": 1, "video_entries": 1, "video_entry_on": 1})
        try:
            r = o.post(f"{API}/entry-effects/ventry3/buy")
            assert r.status_code == 200, r.text
            d = r.json()
            assert d["unlimited"] is True and d["equipped"] == "ventry3"
            after = db.users.find_one({"user_id": o.me["user_id"]})
            assert after.get("coins") == before.get("coins")
        finally:
            restore = {k: before[k] for k in ("video_entries", "video_entry_on") if k in before}
            unset = {k: "" for k in ("video_entries", "video_entry_on") if k not in before}
            upd = {}
            if restore:
                upd["$set"] = restore
            if unset:
                upd["$unset"] = unset
            db.users.update_one({"user_id": o.me["user_id"]}, upd)


# ---- room enter message
def _enter_msgs(host, room_id, uid):
    host.post(f"{API}/rooms/{room_id}/enter", json={})
    msgs = host.get(f"{API}/rooms/{room_id}/state").json()["messages"]
    return [m for m in msgs if m["type"] == "enter" and (m.get("user") or {}).get("user_id") == uid]


class TestRoomEnter:
    def test_enter_with_and_without_video(self):
        host = new_user("vehost")
        r = host.post(f"{API}/rooms", json={"name": "TEST_ventry_room", "mode": "chat"})
        assert r.status_code == 200, r.text
        room_id = r.json()["room_id"]
        track("room", room_id)
        host.post(f"{API}/rooms/{room_id}/enter", json={})
        time.sleep(1.2)
        # user with video entry
        a = new_user("veA")
        set_coins(a, 600_000)
        assert a.post(f"{API}/entry-effects/ventry1/buy").status_code == 200
        assert a.post(f"{API}/rooms/{room_id}/enter", json={}).status_code == 200
        # plain user
        b = new_user("veB")
        assert b.post(f"{API}/rooms/{room_id}/enter", json={}).status_code == 200
        msgs = host.get(f"{API}/rooms/{room_id}/state").json()["messages"]
        ma = [m for m in msgs if m["type"] == "enter" and (m.get("user") or {}).get("user_id") == a.me["user_id"]]
        mb = [m for m in msgs if m["type"] == "enter" and (m.get("user") or {}).get("user_id") == b.me["user_id"]]
        assert ma, msgs
        assert ma[0]["video_entry"].endswith(".mp4") and ma[0]["video_entry_name"] == "Cosmic Lion"
        assert mb and "video_entry" not in mb[0]
