# Iteration 44: Golden Crystal pool - coins back (500/900/1000), candidates on 500, unlimited max, hourly settle
import os
import random
import time
import uuid

import pytest
import requests
from pymongo import MongoClient

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"


def _env(key):
    for line in open("/app/backend/.env"):
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip().strip('"')


MDB = MongoClient(_env("MONGO_URL"))[_env("DB_NAME")]
RUN = uuid.uuid4().hex[:6]
S = {"users": {}, "rooms": [], "pool_keys": []}


def reg(tag):
    s = requests.Session()
    email = f"test_pool44_{tag}_{RUN}@test.com"
    r = s.post(f"{API}/auth/register", json={"email": email, "password": "Test@1234", "name": f"TEST_{tag}"})
    assert r.status_code == 200, r.text
    s.user = r.json()
    s.post(f"{API}/device/ping", json={"device_id": f"dev-{uuid.uuid4().hex}", "fp": uuid.uuid4().hex})
    S["users"][tag] = s
    return s


def coins(s):
    return MDB.users.find_one({"user_id": s.user["user_id"]}, {"coins": 1}).get("coins", 0)


def pool_key():
    return int(time.time() // 3600)


@pytest.fixture(scope="module")
def ctx():
    a, b = reg("sender"), reg("recv")
    MDB.users.update_one({"user_id": a.user["user_id"]}, {"$set": {"coins": 100000}})
    r = a.post(f"{API}/rooms", json={"name": f"TEST_pool_{RUN}", "mode": "chat"})
    assert r.status_code == 200, r.text
    rid = r.json()["room_id"]
    S["rooms"].append(rid)
    for s in (a, b):
        assert s.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    return {"a": a, "b": b, "rid": rid}


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    ids = [s.user["user_id"] for s in S["users"].values()]
    for k in S["pool_keys"]:
        MDB.gift_pools.delete_one({"key": k})
    for rid in S["rooms"]:
        MDB.rooms.delete_one({"room_id": rid})
        MDB.room_messages.delete_many({"room_id": rid})
        MDB.room_presence.delete_many({"room_id": rid})
    if ids:
        # remove TEST users from the real current pool candidates list
        MDB.gift_pools.update_many({}, {"$pull": {"candidates": {"user_id": {"$in": ids}}}})
        for c in ("users", "wallet_logs", "notifications", "user_sessions"):
            MDB[c].delete_many({"user_id": {"$in": ids}})


class TestPoolBacks:
    def test_pool_state_shape(self, ctx):
        r = ctx["a"].get(f"{API}/pool")
        assert r.status_code == 200
        d = r.json()
        assert d["max"] == 0
        assert d["backs"] == [500, 900, 1000]
        assert d["gift"]["id"] == "golden_crystal" and d["gift"]["price"] == 1000
        assert isinstance(d["amount"], int) and isinstance(d["candidates"], list)

    def test_single_gift_back_and_pool_math(self, ctx):
        a, b, rid = ctx["a"], ctx["b"], ctx["rid"]
        before_pool = a.get(f"{API}/pool").json()["amount"]
        c0 = coins(a)
        r = a.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.user["user_id"], "gift_id": "golden_crystal", "count": 1})
        assert r.status_code == 200, r.text
        p = r.json()["pool"]
        assert set(p) >= {"back", "candidate", "rolls"}
        assert len(p["rolls"]) == 1 and p["rolls"][0] in (500, 900, 1000)
        assert p["back"] == sum(p["rolls"])
        assert coins(a) == c0 - 1000 + p["back"]
        assert r.json()["coins"] == coins(a)
        after = a.get(f"{API}/pool").json()
        assert after["amount"] == before_pool + 1000 - p["back"]
        ctx["first"] = p

    def test_multi_gift_rolls_and_candidates(self, ctx):
        a, b, rid = ctx["a"], ctx["b"], ctx["rid"]
        before_pool = a.get(f"{API}/pool").json()["amount"]
        c0 = coins(a)
        r = a.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.user["user_id"], "gift_id": "golden_crystal", "count": 10})
        assert r.status_code == 200, r.text
        p = r.json()["pool"]
        assert len(p["rolls"]) == 10 and all(x in (500, 900, 1000) for x in p["rolls"])
        assert p["back"] == sum(p["rolls"])
        assert coins(a) == c0 - 10000 + p["back"]
        d = a.get(f"{API}/pool").json()
        assert d["amount"] == before_pool + 10000 - p["back"]
        had500 = 500 in p["rolls"] or 500 in ctx["first"]["rolls"]
        ids = [u["user_id"] for u in d["candidates"]]
        assert ids.count(a.user["user_id"]) == (1 if had500 else 0)
        if ctx["first"]["candidate"]:
            assert p["candidate"] is False  # only once per user

    def test_candidate_only_once_after_many(self, ctx):
        a, b, rid = ctx["a"], ctx["b"], ctx["rid"]
        for _ in range(3):
            r = a.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.user["user_id"], "gift_id": "golden_crystal", "count": 10})
            assert r.status_code == 200
        ids = [u["user_id"] for u in a.get(f"{API}/pool").json()["candidates"]]
        assert ids.count(a.user["user_id"]) == 1  # P(no 500 in 41 rolls) ~ 0

    def test_room_chat_back_messages(self, ctx):
        r = ctx["a"].get(f"{API}/rooms/{ctx['rid']}/state")
        assert r.status_code == 200
        msgs = r.json()["messages"]
        texts = [m.get("text", "") for m in msgs if m.get("type") in ("pool_back", "pool_candidate")]
        assert texts, [m.get("type") for m in msgs]
        assert any("coins back" in t for t in texts)
        assert sum(1 for m in msgs if m.get("type") == "pool_candidate") == 1

    def test_insufficient_coins(self, ctx):
        b = ctx["b"]
        MDB.users.update_one({"user_id": b.user["user_id"]}, {"$set": {"coins": 500}})
        r = b.post(f"{API}/rooms/{ctx['rid']}/gift", json={"to_user_id": ctx["a"].user["user_id"], "gift_id": "golden_crystal", "count": 1})
        assert r.status_code == 400


class TestPoolSettle:
    def test_settle_winner_gets_whole_pool(self, ctx):
        a = ctx["a"]
        key = pool_key() - 100000 - random.randint(1, 50000)
        S["pool_keys"].append(key)
        amt = 54321
        MDB.gift_pools.insert_one({"key": key, "amount": amt, "status": "open",
                                   "candidates": [{"user_id": a.user["user_id"], "user": {"user_id": a.user["user_id"], "name": "TEST_sender"}, "ts": time.time()}]})
        c0 = coins(a)
        doc = None
        for _ in range(16):
            time.sleep(3)
            doc = MDB.gift_pools.find_one({"key": key})
            if doc["status"] == "settled":
                break
        assert doc["status"] == "settled", doc["status"]
        assert doc["winner"]["user_id"] == a.user["user_id"]
        assert coins(a) == c0 + amt
        n = MDB.notifications.find_one({"user_id": a.user["user_id"], "type": "wallet", "text": {"$regex": "You won the Golden Crystal pool"}})
        assert n is not None
        assert "54,321" in n["text"]
