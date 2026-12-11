# Iter23: video gifts (vg_1..5), video entries (local H.264), group chats + invites, red packets
import os
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from .conftest import API, OWNER, login, new_user

load_dotenv("/app/backend/.env")
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
GROUPS = []


def mk_group(s, name="TEST_grp", **kw):
    r = s.post(f"{API}/groups", json={"name": name, "category": kw.get("category", "Games"), "description": kw.get("description", "TEST desc")})
    assert r.status_code == 200, r.text
    g = r.json()
    GROUPS.append(g["group_id"])
    return g


def coins(s):
    return db.users.find_one({"user_id": s.me["user_id"]})["coins"]


def diamonds(s):
    return db.users.find_one({"user_id": s.me["user_id"]}).get("diamonds", 0)


def set_coins(s, n):
    db.users.update_one({"user_id": s.me["user_id"]}, {"$set": {"coins": n}})


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    db.red_packets.delete_many({"group_id": {"$in": GROUPS}})
    db.group_msgs.delete_many({"group_id": {"$in": GROUPS}})
    db.group_invites.delete_many({"group_id": {"$in": GROUPS}})
    db.groups.delete_many({"group_id": {"$in": GROUPS}})


@pytest.fixture(scope="module")
def trio():
    a, b, c = new_user("ga"), new_user("gb"), new_user("gc")
    return a, b, c


# ---- gifts
class TestGifts:
    def test_video_gifts(self):
        gifts = requests.get(f"{API}/gifts").json()
        ids = [g["id"] for g in gifts]
        assert not [i for i in ids if i.startswith("fx_")], "old fx_ gifts still present"
        vg = [g for g in gifts if g["id"].startswith("vg_")]
        assert [g["id"] for g in vg] == [f"vg_{i}" for i in range(1, 6)]
        assert [g["price"] for g in vg] == [100000, 200000, 300000, 400000, 500000]
        for i, g in enumerate(vg, 1):
            assert g["fx"] == "video" and g["video"] == f"/gifts3d/video/vg{i}.mp4" and g["image"].endswith(".jpg")
        assert any(i.startswith("p_") for i in ids)
        assert not [g for g in gifts if g.get("fx") == "3d"]

    def test_video_assets_served(self):
        base = API[:-4]
        for p in [f"/gifts3d/video/vg{i}.mp4" for i in range(1, 6)] + [f"/ventry/ventry{i}.mp4" for i in range(1, 5)]:
            r = requests.head(base + p)
            assert r.status_code == 200 and "video/mp4" in r.headers.get("content-type", ""), p

    def test_entry_effects_list(self):
        s = new_user("ve")
        d = s.get(f"{API}/entry-effects").json()
        assert [i["id"] for i in d["items"]] == ["ventry1", "ventry2", "ventry3", "ventry4"]
        assert [i["price"] for i in d["items"]] == [500000, 800000, 8000000, 4000000]
        for i in d["items"]:
            assert i["video"] == f"/ventry/{i['id']}.mp4" and i["poster"] == f"/ventry/{i['id']}.jpg"

    def test_buy_entry_and_room_enter_msg(self, owner):
        s = new_user("vb")
        assert s.post(f"{API}/entry-effects/ventry1/buy").status_code == 400
        set_coins(s, 600000)
        d = s.post(f"{API}/entry-effects/ventry1/buy").json()
        assert d["equipped"] == "ventry1" and coins(s) == 100000
        rooms = owner.get(f"{API}/rooms").json()
        rid = (rooms[0] if isinstance(rooms, list) else rooms["rooms"][0])["room_id"]
        r = s.post(f"{API}/rooms/{rid}/enter", json={})
        assert r.status_code == 200, r.text
        msgs = db.room_messages.find({"room_id": rid, "type": "enter", "user.user_id": s.me["user_id"]})
        m = list(msgs)
        assert m and m[-1].get("video_entry") == "/ventry/ventry1.mp4"
        s.post(f"{API}/rooms/{rid}/leave")


# ---- groups
class TestGroups:
    def test_create_get_list(self, trio):
        a, b, _ = trio
        g = mk_group(a, "TEST_alpha", category="Games")
        assert g["is_owner"] and g["member_count"] == 1 and g["max"] == 500 and g["category"] == "Games"
        d = a.get(f"{API}/groups/{g['group_id']}").json()
        assert d["name"] == "TEST_alpha" and d["members"][0]["user_id"] == a.me["user_id"]
        assert g["group_id"] in [x["group_id"] for x in a.get(f"{API}/groups", params={"scope": "mine"}).json()]
        assert g["group_id"] not in [x["group_id"] for x in b.get(f"{API}/groups", params={"scope": "mine"}).json()]
        pub = b.get(f"{API}/groups", params={"scope": "public", "q": "TEST_alph"}).json()
        assert g["group_id"] in [x["group_id"] for x in pub]
        pub2 = b.get(f"{API}/groups", params={"scope": "public", "q": g["display_id"]}).json()
        assert [x["group_id"] for x in pub2] == [g["group_id"]]

    def test_bad_category_and_validation(self, trio):
        a = trio[0]
        g = mk_group(a, "TEST_cat", category="Nope")
        assert g["category"] == "Making Friends"
        assert a.post(f"{API}/groups", json={"name": ""}).status_code == 422
        assert a.post(f"{API}/groups", json={"name": "x" * 33}).status_code == 422

    def test_whitespace_name(self, trio):
        r = trio[0].post(f"{API}/groups", json={"name": "   "})
        if r.status_code == 200:
            GROUPS.append(r.json()["group_id"])
        assert r.status_code in (400, 422), f"whitespace-only name accepted: {r.json().get('name')!r}"

    def test_messages_join_leave_kick(self, trio):
        a, b, c = trio
        g = mk_group(a, "TEST_msgs")
        gid = g["group_id"]
        assert b.get(f"{API}/groups/{gid}/messages").status_code == 403
        assert b.post(f"{API}/groups/{gid}/messages", json={"text": "hi"}).status_code == 403
        j = b.post(f"{API}/groups/{gid}/join").json()
        assert j["is_member"] and j["member_count"] == 2
        assert b.post(f"{API}/groups/{gid}/join").json()["member_count"] == 2  # idempotent
        assert b.post(f"{API}/groups/{gid}/messages", json={"text": "TEST hello"}).status_code == 200
        msgs = a.get(f"{API}/groups/{gid}/messages").json()
        assert any(m["type"] == "text" and m["text"] == "TEST hello" and m["user"]["user_id"] == b.me["user_id"] for m in msgs)
        assert "_id" not in msgs[0]
        assert a.post(f"{API}/groups/{gid}/leave").status_code == 400
        assert b.post(f"{API}/groups/{gid}/kick/{a.me['user_id']}").status_code == 403
        assert b.post(f"{API}/groups/{gid}/leave").status_code == 200
        assert a.get(f"{API}/groups/{gid}").json()["member_count"] == 1
        c.post(f"{API}/groups/{gid}/join")
        assert a.post(f"{API}/groups/{gid}/kick/{c.me['user_id']}").status_code == 200
        assert c.get(f"{API}/groups/{gid}/messages").status_code == 403
        assert a.get(f"{API}/groups/nope").status_code == 404

    def test_invite_flow(self, trio):
        a, b, c = trio
        g = mk_group(a, "TEST_inv")
        gid = g["group_id"]
        assert b.post(f"{API}/groups/{gid}/invite", json={"user_ids": [c.me["user_id"]]}).status_code == 403
        r = a.post(f"{API}/groups/{gid}/invite", json={"user_ids": [b.me["user_id"], c.me["user_id"], "bogus", a.me["user_id"]]})
        assert r.status_code == 200 and r.json()["sent"] == 2
        assert a.post(f"{API}/groups/{gid}/invite", json={"user_ids": [b.me["user_id"]]}).json()["sent"] == 0  # dup pending
        assert a.post(f"{API}/groups/{gid}/invite", json={"user_ids": []}).status_code == 422
        inv_b = [i for i in b.get(f"{API}/group-invites").json() if i["group"]["group_id"] == gid]
        assert len(inv_b) == 1 and inv_b[0]["from"]["user_id"] == a.me["user_id"]
        assert c.post(f"{API}/group-invites/{inv_b[0]['id']}/accept").status_code == 404  # not mine
        assert b.post(f"{API}/group-invites/{inv_b[0]['id']}/accept").json()["group_id"] == gid
        assert b.post(f"{API}/group-invites/{inv_b[0]['id']}/accept").status_code == 404
        inv_c = [i for i in c.get(f"{API}/group-invites").json() if i["group"]["group_id"] == gid]
        assert c.post(f"{API}/group-invites/{inv_c[0]['id']}/decline").status_code == 200
        d = a.get(f"{API}/groups/{gid}").json()
        assert d["member_count"] == 2 and c.me["user_id"] not in [m["user_id"] for m in d["members"]]
        assert b.post(f"{API}/group-invites/x/foo").status_code == 400

    def test_invite_cap(self, trio):
        a = trio[0]
        g = mk_group(a, "TEST_cap")
        r = a.post(f"{API}/groups/{g['group_id']}/invite", json={"user_ids": [f"fake{i}" for i in range(501)]})
        assert r.status_code == 422
        db.groups.update_one({"group_id": g["group_id"]}, {"$push": {"members": {"$each": [f"fake{i}" for i in range(499)]}}})
        r = a.post(f"{API}/groups/{g['group_id']}/invite", json={"user_ids": [trio[1].me["user_id"]]})
        assert r.status_code == 400
        assert trio[2].post(f"{API}/groups/{g['group_id']}/join").status_code == 400


# ---- red packets
class TestRed:
    def test_lucky_flow(self, trio):
        a, b, c = trio
        g = mk_group(a, "TEST_red")
        gid = g["group_id"]
        b.post(f"{API}/groups/{gid}/join")
        c.post(f"{API}/groups/{gid}/join")
        set_coins(a, 1000)
        assert a.post(f"{API}/groups/{gid}/red", json={"total": 2, "qty": 3}).status_code == 400
        r = a.post(f"{API}/groups/{gid}/red", json={"total": 5000, "qty": 2})
        assert r.status_code == 400 and "Not enough coins" in r.text
        assert coins(a) == 1000
        r = a.post(f"{API}/groups/{gid}/red", json={"total": 600, "qty": 3, "mode": "lucky", "wish": "TEST wish"})
        assert r.status_code == 200, r.text
        red = r.json()
        rid = red["red_id"]
        assert coins(a) == 400 and red["opened"] == 0 and not red["finished"] and red["wish"] == "TEST wish"
        msgs = b.get(f"{API}/groups/{gid}/messages").json()
        rm = [m for m in msgs if m.get("red_id") == rid][0]
        assert rm["type"] == "red" and rm["red"]["my_amount"] is None
        assert a.get(f"{API}/groups/{gid}").json()["last_text"] == "[Red Packet]"
        total = 0
        for s in (b, c, a):
            d0 = diamonds(s)
            o = s.post(f"{API}/red/{rid}/open").json()
            assert o["my_amount"] >= 1
            assert diamonds(s) == d0 + o["my_amount"]
            o2 = s.post(f"{API}/red/{rid}/open").json()
            assert o2["my_amount"] == o["my_amount"] and diamonds(s) == d0 + o["my_amount"]
            total += o["my_amount"]
        fin = a.get(f"{API}/red/{rid}").json()
        assert total == 600 and fin["finished"] and fin["opened"] == 3 and fin["claimed_total"] == 600 and len(fin["claims"]) == 3
        outsider = new_user("go")
        assert outsider.get(f"{API}/red/{rid}").status_code == 403
        assert outsider.post(f"{API}/red/{rid}/open").status_code == 403
        assert a.get(f"{API}/red/nope").status_code == 404

    def test_identical_and_finished(self, trio):
        a, b, c = trio
        g = mk_group(a, "TEST_red2")
        gid = g["group_id"]
        b.post(f"{API}/groups/{gid}/join")
        c.post(f"{API}/groups/{gid}/join")
        set_coins(a, 1000)
        rid = a.post(f"{API}/groups/{gid}/red", json={"total": 100, "qty": 2, "mode": "identical"}).json()["red_id"]
        assert b.post(f"{API}/red/{rid}/open").json()["my_amount"] == 50
        assert c.post(f"{API}/red/{rid}/open").json()["my_amount"] == 50
        d0 = diamonds(a)
        late = a.post(f"{API}/red/{rid}/open").json()
        assert late["my_amount"] is None and late["finished"] and diamonds(a) == d0

    def test_owner_free(self, owner):
        g = mk_group(owner, "TEST_ownred")
        c0 = db.users.find_one({"user_id": owner.me["user_id"]}).get("coins")
        r = owner.post(f"{API}/groups/{g['group_id']}/red", json={"total": 10000, "qty": 1})
        assert r.status_code == 200
        assert db.users.find_one({"user_id": owner.me["user_id"]}).get("coins") == c0


# ---- red packet 24h refund
class TestRefund:
    def test_expired_refund(self, trio):
        a, b, _ = trio
        g = mk_group(a, "TEST_refund")
        gid = g["group_id"]
        b.post(f"{API}/groups/{gid}/join")
        set_coins(a, 1000)
        rid = a.post(f"{API}/groups/{gid}/red", json={"total": 300, "qty": 3, "mode": "identical"}).json()["red_id"]
        b.post(f"{API}/red/{rid}/open")
        assert coins(a) == 700
        db.red_packets.update_one({"red_id": rid}, {"$inc": {"ts": -25 * 3600}})
        r = a.post(f"{API}/red/{rid}/open")
        assert r.status_code == 400 and "expired" in r.text
        assert coins(a) == 900
        a.get(f"{API}/red/{rid}")
        a.get(f"{API}/groups/{gid}/messages")
        assert coins(a) == 900  # refunded once only
        assert a.get(f"{API}/red/{rid}").json()["expired"] is True
