# Iteration 25: CP 40-level table, daily affinity caps (gift 150 / chat 50 / duet 150), guide endpoint
import io
import os
import requests
import pytest
from pymongo import MongoClient
from dotenv import load_dotenv
from conftest import API, new_user, new_room

load_dotenv("/app/backend/.env")
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]

LEVELS = [3000, 8000, 15000, 30000, 50000, 80000, 110000, 150000, 200000, 400000, 600000, 800000, 1_000_000, 1_200_000, 1_500_000,
          1_800_000, 2_100_000, 2_500_000, 3_000_000, 3_500_000, 4_000_000, 4_500_000, 5_000_000, 5_500_000, 6_000_000, 6_500_000, 7_000_000,
          8_000_000, 9_000_000, 10_000_000, 12_000_000, 14_000_000, 16_000_000, 18_000_000, 20_000_000, 24_000_000, 28_000_000, 32_000_000,
          36_000_000, 40_000_000]


def make_pair(tag):
    a, b = new_user(f"{tag}a"), new_user(f"{tag}b")
    assert a.post(f"{API}/cp/request/{b.me['user_id']}").status_code == 200
    inc = b.get(f"{API}/cp/me").json()["incoming"]
    assert b.post(f"{API}/cp/{inc[0]['id']}/accept").status_code == 200
    return a, b


def pts(s):
    return s.get(f"{API}/cp/me").json()["cp"]["points"]


@pytest.fixture(scope="module")
def gifts():
    return requests.get(f"{API}/gifts").json()


@pytest.fixture(scope="module")
def cheap(gifts):
    return min((g for g in gifts if g["id"].startswith("p_") and not g.get("lucky")), key=lambda g: g["price"])


# Guide
def test_guide_levels_caps():
    a, b = make_pair("i25g")
    d = a.get(f"{API}/cp/guide").json()
    assert [x["required"] for x in d["levels"]] == LEVELS
    assert [x["level"] for x in d["levels"]] == list(range(1, 41))
    assert d["caps"] == {"gift": 150, "chat": 50, "duet": 150}
    assert d["today"] == {"gift": 0, "chat": 0, "duet": 0}


# Level computation via cp_points
@pytest.mark.parametrize("p,lv", [(0, 0), (2999, 0), (3000, 1), (7999, 1), (8000, 2), (39_999_999, 39), (40_000_000, 40), (99_000_000, 40)])
def test_level_thresholds(p, lv):
    a, b = make_pair("i25l")
    db.users.update_many({"user_id": {"$in": [a.me["user_id"], b.me["user_id"]]}}, {"$set": {"cp_points": p}})
    cp = a.get(f"{API}/cp/me").json()["cp"]
    assert cp["level"] == lv and cp["max_level"] == 40 and cp["points"] == p
    if lv < 40:
        assert cp["next_required"] == LEVELS[lv] and cp["need"] == LEVELS[lv] - p
    else:
        assert cp["next_required"] is None and cp["need"] == 0
    u = b.get(f"{API}/cp/user/{a.me['user_id']}").json()
    assert u["cp"]["level"] == lv


# Gift cap alone
def test_gift_cap(cheap):
    a, b = make_pair("i25gf")
    rid = new_room(a, name="TEST_i25_gift")
    a.post(f"{API}/rooms/{rid}/enter", json={}); b.post(f"{API}/rooms/{rid}/enter", json={})
    cnt = max(1, 100 // cheap["price"])
    r = a.post(f"{API}/rooms/{rid}/gift", json={"gift_id": cheap["id"], "to_user_id": b.me["user_id"], "count": cnt})
    assert r.status_code == 200, r.text
    first = min(150, cheap["price"] * cnt)
    assert pts(a) == first and pts(b) == first
    r = b.post(f"{API}/rooms/{rid}/gift", json={"gift_id": cheap["id"], "to_user_id": a.me["user_id"], "count": cnt})
    assert r.status_code == 200
    assert pts(a) == min(150, first + cheap["price"] * cnt)
    a.post(f"{API}/rooms/{rid}/gift", json={"gift_id": cheap["id"], "to_user_id": b.me["user_id"], "count": cnt})
    assert pts(a) == 150
    assert a.get(f"{API}/cp/guide").json()["today"]["gift"] == 150


# Chat cap; non-partner DM adds nothing
def test_chat_cap():
    a, b = make_pair("i25c")
    c = new_user("i25cx")
    a.post(f"{API}/dm/{c.me['user_id']}", json={"text": "hi"})
    assert pts(a) == 0
    assert a.post(f"{API}/dm/{b.me['user_id']}", json={"text": "hi"}).status_code == 200
    assert pts(a) == 50 and pts(b) == 50
    b.post(f"{API}/dm/{a.me['user_id']}", json={"text": "hi back"})
    assert pts(a) == 50
    assert a.get(f"{API}/cp/guide").json()["today"]["chat"] == 50


# Mixed: chat first, then gift on same day (cp_daily doc already exists without 'gift' key)
def test_chat_then_gift_same_day(cheap):
    a, b = make_pair("i25m")
    a.post(f"{API}/dm/{b.me['user_id']}", json={"text": "hi"})
    assert pts(a) == 50
    rid = new_room(a, name="TEST_i25_mix")
    a.post(f"{API}/rooms/{rid}/enter", json={}); b.post(f"{API}/rooms/{rid}/enter", json={})
    r = a.post(f"{API}/rooms/{rid}/gift", json={"gift_id": cheap["id"], "to_user_id": b.me["user_id"], "count": max(1, 150 // cheap["price"] + 1)})
    assert r.status_code == 200
    assert pts(a) == 200, f"gift after chat added {pts(a) - 50} (expected 150)"


def _duet(a, b, draft=False):
    song = db.songs.find_one({}, {"_id": 0, "song_id": 1})
    assert song
    wav = b"RIFF" + b"\x00" * 100
    r = a.post(f"{API}/covers", data={"title": "TEST_i25 duet open", "kind": "duet_open", "song_id": song["song_id"]},
               files={"audio": ("a.webm", io.BytesIO(wav), "audio/webm"), "stem": ("s.webm", io.BytesIO(wav), "audio/webm")})
    assert r.status_code == 200, r.text
    oid = r.json()["cover_id"]
    return oid, lambda d: b.post(f"{API}/covers", data={"title": "TEST_i25 duet", "kind": "duet", "duet_of": oid, "draft": str(d).lower()},
                                 files={"audio": ("b.webm", io.BytesIO(wav), "audio/webm")})


# Duet cap alone + draft adds nothing
def test_duet_cap():
    a, b = make_pair("i25d")
    oid, join = _duet(a, b)
    r = join(True)
    assert r.status_code == 200, r.text
    assert pts(a) == 0
    r = join(False)
    assert r.status_code == 200, r.text
    assert pts(a) == 150 and pts(b) == 150
    join(False)
    assert pts(a) == 150
    assert a.get(f"{API}/cp/guide").json()["today"]["duet"] == 150


# Regression: unpair clears points
def test_unpair():
    a, b = make_pair("i25u")
    a.post(f"{API}/dm/{b.me['user_id']}", json={"text": "hi"})
    r = a.post(f"{API}/cp/unpair")
    assert r.status_code == 200 and r.json()["partner"] is None
    assert b.get(f"{API}/cp/me").json()["partner"] is None
