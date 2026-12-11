# Sheep Fight iter31 (HAGO-like): queue of 3, 2s cooldown, space deny, push physics, scoring + wealth crown badges
import asyncio
import json
import time
import pytest
import requests
import websockets
from tests.conftest import API, BASE_URL, new_user

WS = BASE_URL.replace("https://", "wss://").replace("http://", "ws://")


def cookie_hdr(s):
    return "; ".join(f"{c.name}={c.value}" for c in s.cookies)


async def ws_open(s, mid):
    return await websockets.connect(f"{WS}/api/ws/sheep/{mid}", additional_headers={"Cookie": cookie_hdr(s)}, open_timeout=15)


async def recv(ws, pred, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        d = json.loads(await asyncio.wait_for(ws.recv(), timeout=max(0.1, end - time.time())))
        if pred(d):
            return d
    raise AssertionError("message not received")


def st(pred=lambda d: True):
    return lambda d: d.get("type") == "state" and pred(d)


# ---- queue create + REST match ----
class TestSheepQueue:
    def test_queue_bots_and_match(self):
        u = new_user("sh31q")
        r = u.post(f"{API}/sheep/queue", json={"mode": "1v1", "bots": True})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d.get("match_id"), d
        m = u.get(f"{API}/sheep/match/{d['match_id']}").json()
        assert m["lanes"] == 5 and m["field"] == 100 and m["cooldown_s"] == 2.0
        assert len(m["players"]) == 2 and any(p["bot"] for p in m["players"])
        assert all(t["cost"] == 0 for t in m["types"].values())

    def test_lobby_endpoints(self):
        u = new_user("sh31l")
        assert u.get(f"{API}/sheep/stats").status_code == 200
        r = u.post(f"{API}/sheep/party", json={"mode": "1v1"})
        assert r.status_code == 200, r.text
        pid = r.json().get("party_id") or r.json().get("id")
        assert pid
        assert u.get(f"{API}/sheep/party/{pid}").status_code == 200
        assert u.post(f"{API}/sheep/party/{pid}/leave").status_code == 200


# ---- WS state, queue, cooldown deny, space deny, tick rate ----
class TestSheepWS:
    def test_state_deploy_cooldown_space(self):
        u = new_user("sh31w")
        uid = u.me["user_id"]
        mid = u.post(f"{API}/sheep/queue", json={"mode": "1v1", "bots": True}).json()["match_id"]

        async def run():
            w = await ws_open(u, mid)
            d = await recv(w, st(lambda d: d["status"] == "playing"))
            for k in ("sheep", "queue", "next", "cooldown", "scored", "hits", "score", "ends"):
                assert k in d, k
            assert len(d["queue"][uid]) == 3 and all(x in (1, 2, 3, 4) for x in d["queue"][uid])
            assert d["next"][uid] == d["queue"][uid][0]
            # tick rate
            t0 = time.time(); n = 0
            while time.time() - t0 < 2:
                await recv(w, st()); n += 1
            print("states/s", n / 2)
            assert 14 <= n / 2 <= 24, n
            d = await recv(w, st())
            q0 = list(d["queue"][uid])
            pre = {s["id"] for s in d["sheep"]}
            await w.send(json.dumps({"type": "deploy", "lane": 2}))
            d2 = await recv(w, st(lambda x: any(s["team"] == "A" and s["id"] not in pre for s in x["sheep"])), 5)
            sp = next(s for s in d2["sheep"] if s["team"] == "A" and s["id"] not in pre)
            assert sp["size"] == q0[0] and sp["lane"] == 2
            assert d2["queue"][uid][:2] == q0[1:], (q0, d2["queue"][uid])
            assert 1.5 <= d2["cooldown"].get(uid, 0) <= 2.0
            await w.send(json.dumps({"type": "deploy", "lane": 0}))
            dn = await recv(w, lambda x: x.get("type") == "deny", 3)
            assert dn["reason"] == "cooldown"
            # space deny: after cooldown, immediately send two to same lane? second blocked by cooldown, so
            # instead deploy at lane 4 right after cooldown ends, then wait cooldown and deploy again same lane quickly
            await recv(w, st(lambda x: uid not in x["cooldown"]), 4)
            await w.send(json.dumps({"type": "deploy", "lane": 4}))
            await recv(w, st(lambda x: uid in x["cooldown"]), 3)
            # speed check on lane 4 sheep while unopposed
            s1 = await recv(w, st())
            mine = [s for s in s1["sheep"] if s["team"] == "A" and s["lane"] == 4]
            await asyncio.sleep(1)
            s2 = await recv(w, st())
            for a in mine:
                b = next((s for s in s2["sheep"] if s["id"] == a["id"]), None)
                if b and not b["push"] and not a["push"]:
                    v = (b["y"] - a["y"]) / (s2["now"] - s1["now"])
                    print("speed size", a["size"], v)
                    assert 15 <= v <= 32
            await w.close()

        asyncio.run(run())


# ---- push physics via pure function import ----
class TestPushPhysics:
    @pytest.fixture(scope="class")
    def srv(self):
        import sys
        sys.path.insert(0, "/app/backend")
        import server
        return server

    def mk(self, srv, a_sizes, b_sizes):
        m = {"sheep": [], "hits": []}
        i = 0
        y = 40.0
        for sz in a_sizes:
            i += 1
            m["sheep"].append({"id": i, "lane": 0, "team": "A", "size": sz, "w": srv.SHEEP_TYPES[sz]["w"], "y": y})
            y -= srv.sheep_len(sz)
        y = 40.0 + (srv.sheep_len(a_sizes[0]) + srv.sheep_len(b_sizes[0])) / 2
        for sz in b_sizes:
            i += 1
            m["sheep"].append({"id": i, "lane": 0, "team": "B", "size": sz, "w": srv.SHEEP_TYPES[sz]["w"], "y": y})
            y += srv.sheep_len(sz)
        return m

    def run(self, srv, m, secs):
        for _ in range(int(secs / 0.05)):
            srv.sheep_step_lane(m, 0, 0.05)
        return min(s["y"] for s in m["sheep"] if s["team"] == "B")

    def test_heavy_pushes_light(self, srv):
        m = self.mk(srv, [4], [1])
        b0 = min(s["y"] for s in m["sheep"] if s["team"] == "B")
        b1 = self.run(srv, m, 1.0)
        print("heavy push v", b1 - b0)
        assert b1 - b0 >= 12

    def test_light_pushed_back(self, srv):
        m = self.mk(srv, [1], [3])
        b0 = min(s["y"] for s in m["sheep"] if s["team"] == "B")
        b1 = self.run(srv, m, 1.0)
        assert b0 - b1 >= 10

    def test_equal_stall(self, srv):
        m = self.mk(srv, [2], [2])
        b0 = min(s["y"] for s in m["sheep"] if s["team"] == "B")
        b1 = self.run(srv, m, 2.0)
        assert abs(b1 - b0) < 0.5

    def test_stack_beats_single(self, srv):
        m = self.mk(srv, [1, 1, 1], [2])
        b0 = min(s["y"] for s in m["sheep"] if s["team"] == "B")
        b1 = self.run(srv, m, 1.0)
        assert b1 - b0 > 3

    def test_space_and_cooldown_deny(self, srv):
        m = {"players": [{"user_id": "u1", "team": "A"}], "status": "playing", "cooldown": {}, "queue": {"u1": [2, 1, 3]},
             "sheep": [{"id": 1, "lane": 1, "team": "A", "size": 3, "w": 3, "y": 2.0}], "seq": 1}
        assert srv.sheep_deploy(m, "u1", 1) == "space"
        assert m["queue"]["u1"] == [2, 1, 3]
        assert srv.sheep_deploy(m, "u1", 2) == "ok"
        assert m["queue"]["u1"][:2] == [1, 3] and len(m["queue"]["u1"]) == 3
        assert srv.sheep_deploy(m, "u1", 3) == "cooldown"
        assert srv.sheep_deploy(m, "u1", 9) == "invalid"

    def test_wealth_crown(self, srv):
        wc = srv.wealth_crown
        assert wc(0) == ""
        assert wc(1) == wc(9) == "/badges/wealth_black.webp"
        assert wc(10) == wc(14) == "/badges/wealth_green.webp"
        assert wc(15) == wc(19) == "/badges/wealth_purple.webp"
        assert wc(20) == wc(50) == "/badges/wealth_red.webp"
        for c in ("black", "green", "purple", "red"):
            r = requests.get(f"{BASE_URL}/badges/wealth_{c}.webp")
            assert r.status_code == 200 and "html" not in r.headers.get("content-type", ""), c


# ---- full match ends with winner + scoring ----
class TestSheepScoring:
    def test_scoring_reduces_hp(self):
        u = new_user("sh31s")
        uid = u.me["user_id"]
        mid = u.post(f"{API}/sheep/queue", json={"mode": "1v1", "bots": True}).json()["match_id"]

        async def run():
            w = await ws_open(u, mid)
            await recv(w, st(lambda d: d["status"] == "playing"))
            end = time.time() + 40
            scored = []
            last = None
            ln = 0
            while time.time() < end:
                d = await recv(w, st())
                last = d
                if uid not in d["cooldown"]:
                    await w.send(json.dumps({"type": "deploy", "lane": ln % 5})); ln += 1
                scored += d["scored"]
                if scored and any(s["team"] == "A" for s in scored) and any(s["team"] == "B" for s in scored):
                    break
            print("scored", scored[:6], "score", last["score"])
            assert scored, "no scoring in 40s"
            dmgA = sum(s["dmg"] for s in scored if s["team"] == "A")
            assert last["score"]["B"] <= 100 - dmgA + 0.01
            await w.close()

        asyncio.run(run())
