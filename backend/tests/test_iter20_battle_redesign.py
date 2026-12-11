# Iter20: Battle mode redesign - no seats; mic->pick track (A then B), staff start, A sings, song end -> B, gifts score, winner, reset, mode switch
import os
import time
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from tests.conftest import API, new_user, new_room

load_dotenv("/app/backend/.env")
mdb = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]


def st(s, rid):
    r = s.get(f"{API}/rooms/{rid}/state")
    assert r.status_code == 200, r.text
    return r.json()


def songs_list(s):
    sl = s.get(f"{API}/songs").json()
    return sl if isinstance(sl, list) else sl.get("songs", sl.get("items", []))


def gifts_list(s):
    g = s.get(f"{API}/gifts").json()
    if isinstance(g, dict):
        g = g.get("gifts") or g.get("items") or [x for v in g.values() if isinstance(v, list) for x in v]
    return [x for x in g if not x.get("lucky") and x.get("price", 0) > 0]


@pytest.fixture(scope="module")
def ctx():
    host = new_user("b20host")
    rid = new_room(host, "singing", "TEST_battle20_room")
    assert host.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    a, b, c, x = new_user("b20a"), new_user("b20b"), new_user("b20c"), new_user("b20x")
    sl = songs_list(host)
    assert len(sl) >= 2
    gl = sorted(gifts_list(host), key=lambda g: g["price"])
    return dict(host=host, rid=rid, a=a, b=b, c=c, x=x, songs=sl, gifts=gl)


# mode switch with only 1 user (host) in room
def test_switch_to_battle_single_user(ctx):
    rid, host = ctx["rid"], ctx["host"]
    assert ctx["a"].patch(f"{API}/rooms/{rid}", json={"mode": "battle"}).status_code == 403
    r = host.patch(f"{API}/rooms/{rid}", json={"mode": "battle"})
    assert r.status_code == 200, r.text
    d = st(host, rid)
    assert d["room"]["mode"] == "battle" if "mode" in d["room"] else True
    bt = d["battle"]
    assert bt["status"] == "lobby" and bt["a"] is None and bt["b"] is None
    assert bt["score"] == {"a": 0, "b": 0}


# pick A via /queue, B via /battle/pick, third rejected, re-pick changes
def test_pick_slots(ctx):
    rid, s0, s1 = ctx["rid"], ctx["songs"][0]["song_id"], ctx["songs"][1]["song_id"]
    for u in (ctx["a"], ctx["b"], ctx["c"], ctx["x"]):
        assert u.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    # not entered -> 423
    stranger = new_user("b20s")
    assert stranger.post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": s0}).status_code == 423
    assert ctx["a"].post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": "nope_xx"}).status_code == 404
    r = ctx["a"].post(f"{API}/rooms/{rid}/queue", json={"song_id": s0})
    assert r.status_code == 200 and r.json()["slot"] == "a", r.text
    r = ctx["b"].post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": s1})
    assert r.status_code == 200 and r.json()["slot"] == "b", r.text
    r = ctx["c"].post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": s0})
    assert r.status_code == 400 and "already set" in r.json()["detail"], r.text
    r = ctx["a"].post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": s1})
    assert r.status_code == 200 and r.json()["slot"] == "a"
    bt = st(ctx["x"], rid)["battle"]
    assert bt["a"]["user"]["user_id"] == ctx["a"].me["user_id"] and bt["a"]["song"]["song_id"] == s1
    assert bt["b"]["user"]["user_id"] == ctx["b"].me["user_id"] and bt["b"]["song"]["title"]
    # nobody seated
    assert all(not s["user_id"] for s in st(ctx["x"], rid)["seats"][1:])


# leave in lobby; A leaving promotes B to A
def test_leave_lobby(ctx):
    rid, s0 = ctx["rid"], ctx["songs"][0]["song_id"]
    assert ctx["a"].post(f"{API}/rooms/{rid}/battle/leave").status_code == 200
    bt = st(ctx["host"], rid)["battle"]
    assert bt["a"]["user"]["user_id"] == ctx["b"].me["user_id"] and bt["b"] is None
    # restore: b leaves, a picks first, then b
    assert ctx["b"].post(f"{API}/rooms/{rid}/battle/leave").status_code == 200
    assert ctx["a"].post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": s0}).json()["slot"] == "a"
    assert ctx["b"].post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": ctx["songs"][1]["song_id"]}).json()["slot"] == "b"


# start: staff only, auto-started song A
def test_start_permissions_and_live(ctx):
    rid = ctx["rid"]
    r = ctx["a"].post(f"{API}/rooms/{rid}/battle/start")
    assert r.status_code == 403
    r = ctx["host"].post(f"{API}/rooms/{rid}/battle/start")
    assert r.status_code == 200, r.text
    d = st(ctx["x"], rid)
    assert d["battle"]["status"] == "live" and d["battle"]["turn"] == "a"
    cs = d["current_song"]
    assert cs["singer_id"] == ctx["a"].me["user_id"] and cs["song_id"] == ctx["songs"][0]["song_id"]
    assert cs["started_at"]
    assert "lyrics" in cs["song"]
    # pick during live rejected
    r = ctx["c"].post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": ctx["songs"][0]["song_id"]})
    assert r.status_code == 400 and "live" in r.json()["detail"].lower()
    assert ctx["a"].post(f"{API}/rooms/{rid}/battle/leave").status_code == 400
    # second start rejected
    assert ctx["host"].post(f"{API}/rooms/{rid}/battle/start").status_code == 400


# mic without seat for current singer; others 400
def test_mic_singer_unseated(ctx):
    rid = ctx["rid"]
    assert ctx["a"].post(f"{API}/rooms/{rid}/mic", json={"on": True}).status_code == 200
    assert ctx["b"].post(f"{API}/rooms/{rid}/mic", json={"on": True}).status_code == 400


# gifts increment score
def test_gifts_score(ctx):
    rid, g = ctx["rid"], ctx["gifts"][0]
    for k in ("x", "c"):
        mdb.users.update_one({"user_id": ctx[k].me["user_id"]}, {"$set": {"coins": 100000}})
    r = ctx["x"].post(f"{API}/rooms/{rid}/gift", json={"to_user_id": ctx["a"].me["user_id"], "gift_id": g["id"], "count": 2})
    assert r.status_code == 200, r.text
    assert st(ctx["host"], rid)["battle"]["score"]["a"] == g["price"] * 2
    ctx["g_a"] = g["price"] * 2


# skip by non-singer non-staff 403; singer end -> B auto-started
def test_round2(ctx):
    rid = ctx["rid"]
    assert ctx["c"].post(f"{API}/rooms/{rid}/song/end").status_code == 403
    assert ctx["a"].post(f"{API}/rooms/{rid}/song/end").status_code == 200
    d = st(ctx["host"], rid)
    assert d["battle"]["turn"] == "b" and d["battle"]["status"] == "live"
    cs = d["current_song"]
    assert cs["singer_id"] == ctx["b"].me["user_id"] and cs["started_at"] and cs["song_id"] == ctx["songs"][1]["song_id"]
    texts = [m["text"] for m in mdb.room_messages.find({"room_id": rid, "type": "system"}, {"_id": 0})]
    assert any(t.startswith("Round 2:") and "is singing now!" in t for t in texts), texts
    assert ctx["b"].post(f"{API}/rooms/{rid}/mic", json={"on": True}).status_code == 200
    assert ctx["a"].post(f"{API}/rooms/{rid}/mic", json={"on": True}).status_code == 400


# B gets more gifts, staff skip ends battle -> winner b
def test_end_winner(ctx):
    rid, g = ctx["rid"], ctx["gifts"][0]
    cnt = (ctx["g_a"] // g["price"]) + 1
    r = ctx["c"].post(f"{API}/rooms/{rid}/gift", json={"to_user_id": ctx["b"].me["user_id"], "gift_id": g["id"], "count": cnt})
    assert r.status_code == 200, r.text
    assert ctx["host"].post(f"{API}/rooms/{rid}/song/end").status_code == 200
    d = st(ctx["x"], rid)
    bt = d["battle"]
    assert bt["status"] == "ended" and bt["winner"] == "b", bt
    assert bt["score"]["b"] == g["price"] * cnt
    assert d["current_song"] is None
    texts = [m["text"] for m in mdb.room_messages.find({"room_id": rid, "type": "system"}, {"_id": 0})]
    assert f"{ctx['b'].me['name']} WON the battle!" in texts
    # gift after end no score change
    ctx["x"].post(f"{API}/rooms/{rid}/gift", json={"to_user_id": ctx["a"].me["user_id"], "gift_id": g["id"], "count": 1})
    assert st(ctx["x"], rid)["battle"]["score"]["a"] == ctx["g_a"]


# after 20s window battle returns to fresh lobby
def test_auto_lobby_after_end(ctx):
    rid = ctx["rid"]
    mdb.rooms.update_one({"room_id": rid}, {"$set": {"battle.ended_at": time.time() - 25}})
    bt = st(ctx["host"], rid)["battle"]
    assert bt["status"] == "lobby" and bt["a"] is None and bt["b"] is None and bt["score"] == {"a": 0, "b": 0}


# reset by staff only
def test_reset(ctx):
    rid = ctx["rid"]
    ctx["a"].post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": ctx["songs"][0]["song_id"]})
    assert ctx["a"].post(f"{API}/rooms/{rid}/battle/reset").status_code == 403
    assert ctx["host"].post(f"{API}/rooms/{rid}/battle/reset").status_code == 200
    bt = st(ctx["host"], rid)["battle"]
    assert bt["status"] == "lobby" and bt["a"] is None


# switching away clears battle; singing queue works again
def test_switch_away_and_regression(ctx):
    rid, host = ctx["rid"], ctx["host"]
    ctx["a"].post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": ctx["songs"][0]["song_id"]})
    assert host.patch(f"{API}/rooms/{rid}", json={"mode": "singing"}).status_code == 200
    d = st(host, rid)
    assert d["battle"] is None
    assert mdb.rooms.find_one({"room_id": rid})["battle"] is None
    assert ctx["a"].post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": ctx["songs"][0]["song_id"]}).status_code == 400
    r = ctx["a"].post(f"{API}/rooms/{rid}/queue", json={"song_id": ctx["songs"][0]["song_id"]})
    assert r.status_code == 200, r.text
    cs = st(host, rid)["current_song"]
    assert cs and cs["singer_id"] == ctx["a"].me["user_id"] and cs["started_at"] is None
    assert host.patch(f"{API}/rooms/{rid}", json={"mode": "chat"}).status_code == 200
    assert st(host, rid)["current_song"] is None
    assert ctx["a"].post(f"{API}/rooms/{rid}/queue", json={"song_id": ctx["songs"][0]["song_id"]}).status_code == 400
    assert host.patch(f"{API}/rooms/{rid}", json={"mode": "ktv"}).status_code == 200
    r = ctx["a"].post(f"{API}/rooms/{rid}/queue", json={"song_id": ctx["songs"][0]["song_id"]})
    assert r.status_code == 400 and "seat" in r.json()["detail"].lower()


# singer leaves (stale) during battle -> advances
def test_stale_singer_advances(ctx):
    rid, host = ctx["rid"], ctx["host"]
    assert host.patch(f"{API}/rooms/{rid}", json={"mode": "battle"}).status_code == 200
    ctx["a"].post(f"{API}/rooms/{rid}/enter", json={})
    ctx["b"].post(f"{API}/rooms/{rid}/enter", json={})
    assert ctx["a"].post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": ctx["songs"][0]["song_id"]}).status_code == 200
    assert ctx["b"].post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": ctx["songs"][1]["song_id"]}).status_code == 200
    assert host.post(f"{API}/rooms/{rid}/battle/start").status_code == 200
    mdb.rooms.update_one({"room_id": rid}, {"$set": {"current_song.started_at": time.time() - 30}})
    mdb.room_presence.update_one({"room_id": rid, "user_id": ctx["a"].me["user_id"]}, {"$set": {"last_seen": time.time() - 1000}})
    d = st(host, rid)
    assert d["battle"]["turn"] == "b", d["battle"]
    assert d["current_song"]["singer_id"] == ctx["b"].me["user_id"]
    assert host.patch(f"{API}/rooms/{rid}", json={"mode": "singing"}).status_code == 200
