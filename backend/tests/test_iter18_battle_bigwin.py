# Iter18: Room Battle mode (start/stop/validation/score/end/winner msg/hide) + big_win state key + game state sanity
import os
import time
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from tests.conftest import API, new_user, new_room, login, OWNER

load_dotenv("/app/backend/.env")
mdb = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]


def seat_user(host, rid, u, idx):
    assert u.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    r = u.post(f"{API}/rooms/{rid}/seat/take", json={"index": idx})
    assert r.status_code == 200 and r.json()["status"] == "requested", r.text
    st = host.get(f"{API}/rooms/{rid}/state").json()
    req = [q for q in st["requests"] if q["user_id"] == u.me["user_id"]][0]
    r = host.post(f"{API}/rooms/{rid}/requests/{req['id']}/approve")
    assert r.status_code == 200, r.text


@pytest.fixture(scope="module")
def ctx():
    host = new_user("b18host")
    rid = new_room(host, "chat", "TEST_battle_room")
    assert host.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    a, b, c, outsider = new_user("b18a"), new_user("b18b"), new_user("b18c"), new_user("b18x")
    seat_user(host, rid, a, 1)
    seat_user(host, rid, b, 2)
    seat_user(host, rid, c, 3)
    assert outsider.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    gifts = requests.get(f"{API}/gifts").json()
    gl = gifts if isinstance(gifts, list) else gifts.get("gifts", [])
    gift = sorted([g for g in gl if not g.get("lucky")], key=lambda g: g["price"])[0]
    own = login(**OWNER)
    assert own.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    return dict(host=host, rid=rid, a=a, b=b, c=c, x=outsider, gift=gift, owner=own)


def st(s, rid):
    r = s.get(f"{API}/rooms/{rid}/state")
    assert r.status_code == 200, r.text
    return r.json()


def test_start_validation(ctx):
    rid, a, b, x = ctx["rid"], ctx["a"], ctx["b"], ctx["x"]
    body = {"a_user_id": a.me["user_id"], "b_user_id": b.me["user_id"]}
    assert a.post(f"{API}/rooms/{rid}/battle/start", json=body).status_code == 403
    assert x.post(f"{API}/rooms/{rid}/battle/start", json=body).status_code == 403
    r = ctx["host"].post(f"{API}/rooms/{rid}/battle/start", json={"a_user_id": a.me["user_id"], "b_user_id": a.me["user_id"]})
    assert r.status_code == 400 and "different" in r.json()["detail"].lower()
    r = ctx["host"].post(f"{API}/rooms/{rid}/battle/start", json={"a_user_id": a.me["user_id"], "b_user_id": x.me["user_id"]})
    assert r.status_code == 400 and "seat" in r.json()["detail"].lower()
    assert x.post(f"{API}/rooms/{rid}/battle/stop").status_code == 403


def test_start_and_state(ctx):
    rid, a, b, host = ctx["rid"], ctx["a"], ctx["b"], ctx["host"]
    r = host.post(f"{API}/rooms/{rid}/battle/start", json={"a_user_id": a.me["user_id"], "b_user_id": b.me["user_id"]})
    assert r.status_code == 200, r.text
    r2 = host.post(f"{API}/rooms/{rid}/battle/start", json={"a_user_id": a.me["user_id"], "b_user_id": b.me["user_id"]})
    assert r2.status_code == 400 and "already" in r2.json()["detail"].lower()
    d = st(ctx["x"], rid)
    bt = d["battle"]
    assert bt["status"] == "live" and bt["turn"] == "a" and bt["turn_secs"] == 180
    assert bt["a"]["user_id"] == a.me["user_id"] and bt["b"]["user_id"] == b.me["user_id"]
    assert "password_hash" not in bt["a"] and "email" not in bt["a"]
    assert bt["score"] == {"a": 0, "b": 0}
    assert 170 <= bt["ends_in"] <= 180
    assert any("Battle started" in m["text"] for m in d["messages"] if m["type"] == "system")


def test_gift_scores(ctx):
    rid, a, b, c, g, own = ctx["rid"], ctx["a"], ctx["b"], ctx["c"], ctx["gift"], ctx["owner"]
    for to, cnt in ((a, 3), (b, 1), (c, 5)):
        r = own.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": to.me["user_id"], "gift_id": g["id"], "count": cnt})
        assert r.status_code == 200, r.text
    # non-staff sender from audience
    r = ctx["x"].post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": g["id"], "count": 1})
    assert r.status_code == 200, r.text
    bt = st(ctx["host"], rid)["battle"]
    assert bt["score"] == {"a": 3 * g["price"], "b": 2 * g["price"]}, (bt["score"], g)


def test_turn_b(ctx):
    rid = ctx["rid"]
    mdb.rooms.update_one({"room_id": rid}, {"$inc": {"battle.started_at": -185}})
    bt = st(ctx["host"], rid)["battle"]
    assert bt["turn"] == "b" and bt["status"] == "live" and 165 <= bt["ends_in"] <= 176


def test_end_winner_and_hide(ctx):
    rid, a, g, own = ctx["rid"], ctx["a"], ctx["gift"], ctx["owner"]
    mdb.rooms.update_one({"room_id": rid}, {"$set": {"battle.started_at": time.time() - 361}})
    d = st(ctx["host"], rid)
    bt = d["battle"]
    assert bt["status"] == "ended" and bt["winner"] == "a" and bt["turn"] is None and bt["ends_in"] == 0
    d2 = st(ctx["b"], rid)
    wins = [m for m in d2["messages"] if m["type"] == "system" and "WON the battle" in m["text"]]
    assert len(wins) == 1 and wins[0]["text"] == f"{a.me['name']} WON the battle!"
    # gift after end doesn't count
    own.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": ctx["b"].me["user_id"], "gift_id": g["id"], "count": 10})
    assert st(ctx["host"], rid)["battle"]["score"]["b"] == 2 * g["price"]
    # hidden 20s after end
    mdb.rooms.update_one({"room_id": rid}, {"$set": {"battle.started_at": time.time() - 382}})
    assert st(ctx["host"], rid)["battle"] is None


def test_draw_and_stop(ctx):
    rid, a, b, c, host = ctx["rid"], ctx["a"], ctx["b"], ctx["c"], ctx["host"]
    r = host.post(f"{API}/rooms/{rid}/battle/start", json={"a_user_id": b.me["user_id"], "b_user_id": c.me["user_id"]})
    assert r.status_code == 200, r.text
    mdb.rooms.update_one({"room_id": rid}, {"$set": {"battle.started_at": time.time() - 361}})
    d = st(host, rid)
    assert d["battle"]["winner"] == "draw"
    assert any(m["text"] == "Battle ended in a draw!" for m in st(host, rid)["messages"])
    r = host.post(f"{API}/rooms/{rid}/battle/start", json={"a_user_id": a.me["user_id"], "b_user_id": c.me["user_id"]})
    assert r.status_code == 200
    assert st(host, rid)["battle"]["status"] == "live"
    r = host.post(f"{API}/rooms/{rid}/battle/stop")
    assert r.status_code == 200
    assert st(host, rid)["battle"] is None
    assert mdb.rooms.find_one({"room_id": rid})["battle"] is None


def test_global_owner_can_start(ctx):
    rid, a, b, own = ctx["rid"], ctx["a"], ctx["b"], ctx["owner"]
    r = own.post(f"{API}/rooms/{rid}/battle/start", json={"a_user_id": a.me["user_id"], "b_user_id": b.me["user_id"]})
    assert r.status_code == 200, r.text
    assert own.post(f"{API}/rooms/{rid}/battle/stop").status_code == 200


def test_bigwin_key_and_game_state(ctx):
    d = st(ctx["host"], ctx["rid"])
    assert "big_win" in d
    assert d["big_win"] is None or (d["big_win"]["mult"] >= 45 and "user" in d["big_win"])
    r = ctx["host"].get(f"{API}/game/state")
    assert r.status_code == 200
    gs = r.json()
    assert {c["id"]: c["mult"] for c in gs["cards"]}["green"] == 45
    assert gs["phase"] in ("betting", "reveal")
