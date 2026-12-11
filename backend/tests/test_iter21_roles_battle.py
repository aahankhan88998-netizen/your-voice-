# Iter21: room admins in state (role tags source), battle pick race (409), battle/leave membership, gift to unseated battle singer
import os
import concurrent.futures as cf
from pymongo import MongoClient
from dotenv import load_dotenv
from tests.conftest import API, new_user, new_room

load_dotenv("/app/backend/.env")
mdb = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]


def songs(s):
    return s.get(f"{API}/songs").json()


# Room roles: state exposes owner_id + admins used by RoomRoleTag
def test_state_has_owner_and_admins_per_room():
    h, d, y = new_user("r21h"), new_user("r21d"), new_user("r21y")
    rx, ry = new_room(h, "chat", "TEST_r21_x"), new_room(y, "chat", "TEST_r21_y")
    for s in (h, d):
        assert s.post(f"{API}/rooms/{rx}/enter", json={}).status_code == 200
        assert s.post(f"{API}/rooms/{ry}/enter", json={}).status_code == 200
    assert h.post(f"{API}/rooms/{rx}/users/{d.me['user_id']}/admin").status_code == 200
    sx = d.get(f"{API}/rooms/{rx}/state").json()
    assert sx["room"]["owner_id"] == h.me["user_id"]
    assert [a["user_id"] for a in sx["admins"]] == [d.me["user_id"]]
    sy = h.get(f"{API}/rooms/{ry}/state").json()
    assert sy["room"]["owner_id"] == y.me["user_id"]
    assert sy["admins"] == []


# Room admin cannot grant admin
def test_admin_cannot_grant_admin():
    h, d, u = new_user("r21h2"), new_user("r21d2"), new_user("r21u2")
    rx = new_room(h, "chat", "TEST_r21_x2")
    for s in (h, d, u):
        s.post(f"{API}/rooms/{rx}/enter", json={})
    h.post(f"{API}/rooms/{rx}/users/{d.me['user_id']}/admin")
    r = d.post(f"{API}/rooms/{rx}/users/{u.me['user_id']}/admin")
    assert r.status_code == 403


# Battle pick race: two users can't both take slot A
def test_concurrent_pick_slot_a():
    host = new_user("b21h")
    rid = new_room(host, "battle", "TEST_b21_pick")
    a, b = new_user("b21a"), new_user("b21b")
    for u in (host, a, b):
        u.post(f"{API}/rooms/{rid}/enter", json={})
    sl = songs(host)
    with cf.ThreadPoolExecutor(2) as ex:
        res = list(ex.map(lambda s: s.post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": sl[0]["song_id"]}), [a, b]))
    codes = sorted(r.status_code for r in res)
    bt = host.get(f"{API}/rooms/{rid}/state").json()["battle"]
    host.patch(f"{API}/rooms/{rid}", json={"mode": "chat"})
    ids = {bt[k]["user"]["user_id"] for k in ("a", "b") if bt.get(k)}
    slots = [r.json().get("slot") for r in res if r.status_code == 200]
    assert len(set(slots)) == len(slots), f"both got same slot {slots}"
    assert codes in ([200, 200], [200, 409]), codes
    assert len(ids) == codes.count(200)


# battle/leave requires membership
def test_battle_leave_requires_membership():
    host = new_user("b21lh")
    rid = new_room(host, "battle", "TEST_b21_leave")
    host.post(f"{API}/rooms/{rid}/enter", json={})
    stranger = new_user("b21ls")
    r = stranger.post(f"{API}/rooms/{rid}/battle/leave")
    host.patch(f"{API}/rooms/{rid}", json={"mode": "chat"})
    assert r.status_code in (403, 423), r.status_code


# Gift to unseated battle singer increments battle score
def test_gift_unseated_battle_singer_scores():
    host = new_user("b21gh")
    rid = new_room(host, "battle", "TEST_b21_gift")
    a, b, g = new_user("b21ga"), new_user("b21gb"), new_user("b21gg")
    for u in (host, a, b, g):
        u.post(f"{API}/rooms/{rid}/enter", json={})
    mdb.users.update_one({"user_id": g.me["user_id"]}, {"$set": {"coins": 100000}})
    sl = songs(host)
    assert a.post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": sl[0]["song_id"]}).status_code == 200
    assert b.post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": sl[1]["song_id"]}).status_code == 200
    assert host.post(f"{API}/rooms/{rid}/battle/start").status_code == 200
    gifts = g.get(f"{API}/gifts").json()
    gifts = gifts if isinstance(gifts, list) else gifts.get("gifts", [])
    gid = next(x["id"] for x in gifts if not x.get("lucky") and x.get("price", 0) > 0)
    r1 = g.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": a.me["user_id"], "gift_id": gid, "count": 1})
    r2 = g.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": gid, "count": 2})
    bt = host.get(f"{API}/rooms/{rid}/state").json()["battle"]
    host.patch(f"{API}/rooms/{rid}", json={"mode": "chat"})
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
    assert bt["score"]["a"] > 0 and bt["score"]["b"] == 2 * bt["score"]["a"], bt["score"]
