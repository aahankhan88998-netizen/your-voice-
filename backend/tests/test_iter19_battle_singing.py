# Iter19: Battle singing mode - turn singer picks track (queue battle branch), start, turn switch clears A's song,
# song end doesn't advance queue during battle, end clears song + winner msg in same response, stale-live settle on new start
import os
import time
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from tests.conftest import API, new_user, new_room

load_dotenv("/app/backend/.env")
mdb = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]


def seat_user(host, rid, u, idx):
    assert u.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    r = u.post(f"{API}/rooms/{rid}/seat/take", json={"index": idx})
    assert r.status_code == 200, r.text
    if r.json().get("status") == "requested":
        req = [q for q in host.get(f"{API}/rooms/{rid}/state").json()["requests"] if q["user_id"] == u.me["user_id"]][0]
        assert host.post(f"{API}/rooms/{rid}/requests/{req['id']}/approve").status_code == 200


def st(s, rid):
    r = s.get(f"{API}/rooms/{rid}/state")
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(scope="module")
def ctx():
    host = new_user("b19host")
    rid = new_room(host, "chat", "TEST_battle19_room")
    assert host.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    a, b, c, x = new_user("b19a"), new_user("b19b"), new_user("b19c"), new_user("b19x")
    seat_user(host, rid, a, 1)
    seat_user(host, rid, b, 2)
    seat_user(host, rid, c, 3)
    assert x.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    sl = host.get(f"{API}/songs").json()
    sl = sl if isinstance(sl, list) else sl.get("songs", sl.get("items", []))
    assert len(sl) >= 2
    return dict(host=host, rid=rid, a=a, b=b, c=c, x=x, songs=sl)


def test_start_clears_current_song(ctx):
    rid, host, a, b = ctx["rid"], ctx["host"], ctx["a"], ctx["b"]
    mdb.rooms.update_one({"room_id": rid}, {"$set": {"current_song": {"song_id": ctx["songs"][0]["song_id"], "singer_id": ctx["c"].me["user_id"], "started_at": None, "created_at": time.time(), "score": 0}}})
    r = host.post(f"{API}/rooms/{rid}/battle/start", json={"a_user_id": a.me["user_id"], "b_user_id": b.me["user_id"]})
    assert r.status_code == 200, r.text
    assert mdb.rooms.find_one({"room_id": rid})["current_song"] is None
    assert st(host, rid)["current_song"] is None


def test_queue_permissions_turn_a(ctx):
    rid, sid = ctx["rid"], ctx["songs"][0]["song_id"]
    for u in (ctx["b"], ctx["c"], ctx["x"], ctx["host"]):
        r = u.post(f"{API}/rooms/{rid}/queue", json={"song_id": sid})
        assert r.status_code == 400 and "only the singer whose turn" in r.json()["detail"].lower(), r.text
    r = ctx["a"].post(f"{API}/rooms/{rid}/queue", json={"song_id": "nope_xx"})
    assert r.status_code == 404
    r = ctx["a"].post(f"{API}/rooms/{rid}/queue", json={"song_id": sid})
    assert r.status_code == 200, r.text
    cs = st(ctx["x"], rid)["current_song"]
    assert cs["singer_id"] == ctx["a"].me["user_id"] and cs["started_at"] is None and cs["song_id"] == sid
    assert cs["song"] and cs["song"].get("title")


def test_start_song_and_lyrics(ctx):
    rid = ctx["rid"]
    assert ctx["b"].post(f"{API}/rooms/{rid}/song/start").status_code == 403
    r = ctx["a"].post(f"{API}/rooms/{rid}/song/start")
    assert r.status_code == 200 and r.json()["started_at"]
    cs = st(ctx["host"], rid)["current_song"]
    assert cs["started_at"]
    print("song keys:", list(cs["song"].keys()))
    assert "lyrics" in cs["song"] and cs["song"]["lyrics"]


def test_repick_replaces_song(ctx):
    rid, s2 = ctx["rid"], ctx["songs"][1]["song_id"]
    r = ctx["a"].post(f"{API}/rooms/{rid}/queue", json={"song_id": s2})
    assert r.status_code == 200
    cs = st(ctx["host"], rid)["current_song"]
    assert cs["song_id"] == s2 and cs["started_at"] is None


def test_song_end_does_not_advance_queue(ctx):
    rid = ctx["rid"]
    # inject a queued song from c directly into queue; must not start during battle
    mdb.rooms.update_one({"room_id": rid}, {"$push": {"queue": {"id": "TEST_q19", "song_id": ctx["songs"][0]["song_id"], "user_id": ctx["c"].me["user_id"]}}})
    assert ctx["a"].post(f"{API}/rooms/{rid}/song/end").status_code == 200
    d = st(ctx["host"], rid)
    assert d["current_song"] is None
    assert any(q["id"] == "TEST_q19" for q in d["queue"])
    mdb.rooms.update_one({"room_id": rid}, {"$pull": {"queue": {"id": "TEST_q19"}}})


def test_turn_switch_clears_a_song(ctx):
    rid, sid = ctx["rid"], ctx["songs"][0]["song_id"]
    assert ctx["a"].post(f"{API}/rooms/{rid}/queue", json={"song_id": sid}).status_code == 200
    mdb.rooms.update_one({"room_id": rid}, {"$set": {"battle.started_at": time.time() - 181}})
    d1 = st(ctx["host"], rid)
    assert d1["battle"]["turn"] == "b"
    first_poll = d1["current_song"]
    assert mdb.rooms.find_one({"room_id": rid})["current_song"] is None
    assert st(ctx["host"], rid)["current_song"] is None
    # strict: same poll that reports turn b should not still show A's song
    assert first_poll is None, f"first poll after switch still shows A's song: singer={first_poll and first_poll['singer_id']}"


def test_turn_b_pick(ctx):
    rid, sid = ctx["rid"], ctx["songs"][1]["song_id"]
    r = ctx["a"].post(f"{API}/rooms/{rid}/queue", json={"song_id": sid})
    assert r.status_code == 400
    r = ctx["b"].post(f"{API}/rooms/{rid}/queue", json={"song_id": sid})
    assert r.status_code == 200
    cs = st(ctx["x"], rid)["current_song"]
    assert cs["singer_id"] == ctx["b"].me["user_id"]
    assert ctx["b"].post(f"{API}/rooms/{rid}/song/start").status_code == 200
    # current_song should persist across polls during b's turn
    assert st(ctx["host"], rid)["current_song"]["singer_id"] == ctx["b"].me["user_id"]


def test_end_clears_song_and_winner_msg_same_response(ctx):
    rid = ctx["rid"]
    mdb.rooms.update_one({"room_id": rid}, {"$set": {"battle.started_at": time.time() - 361}})
    d = st(ctx["c"], rid)
    assert d["battle"]["status"] == "ended"
    wins = [m for m in d["messages"] if m["type"] == "system" and ("WON the battle" in m["text"] or "draw" in m["text"])]
    assert len(wins) == 1, [m["text"] for m in d["messages"]]
    assert mdb.rooms.find_one({"room_id": rid})["current_song"] is None
    first_cs = d["current_song"]
    assert st(ctx["c"], rid)["current_song"] is None
    assert first_cs is None, "response reporting ended still includes B's current_song"


def test_after_end_queue_normal_chat_mode(ctx):
    r = ctx["a"].post(f"{API}/rooms/{ctx['rid']}/queue", json={"song_id": ctx["songs"][0]["song_id"]})
    assert r.status_code == 400 and "chat mode" in r.json()["detail"].lower()


def test_stale_live_settled_on_new_start(ctx):
    rid, host, a, b, c = ctx["rid"], ctx["host"], ctx["a"], ctx["b"], ctx["c"]
    mdb.rooms.update_one({"room_id": rid}, {"$set": {"battle.started_at": time.time() - 400}})
    r = host.post(f"{API}/rooms/{rid}/battle/start", json={"a_user_id": b.me["user_id"], "b_user_id": c.me["user_id"]})
    assert r.status_code == 200
    # set stale live without any poll
    mdb.rooms.update_one({"room_id": rid}, {"$set": {"battle.started_at": time.time() - 365, "battle.score": {"a": 0, "b": 50}}})
    since = time.time() - 1
    r = host.post(f"{API}/rooms/{rid}/battle/start", json={"a_user_id": a.me["user_id"], "b_user_id": b.me["user_id"]})
    assert r.status_code == 200, r.text
    msgs = list(mdb.room_messages.find({"room_id": rid, "ts": {"$gt": since}, "type": "system"}, {"_id": 0}))
    texts = [m["text"] for m in msgs]
    assert f"{c.me['name']} WON the battle!" in texts, texts
    assert st(host, rid)["battle"]["status"] == "live"
    assert host.post(f"{API}/rooms/{rid}/battle/stop").status_code == 200
