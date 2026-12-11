# Sheep Fight (1v1 / 2v2) — matchmaking queue, match info, WS game logic, stats, voice room presence
import asyncio
import json
import time
import pytest
import websockets
from tests.conftest import API, BASE_URL, login, new_user

WS = BASE_URL.replace("https://", "wss://").replace("http://", "ws://")
U1 = ("ventry_t1@test.com", "Test@1234")
U2 = ("grp_t2@test.com", "Test@1234")


def cookie_hdr(s):
    return "; ".join(f"{c.name}={c.value}" for c in s.cookies)


async def ws_open(s, path):
    return await websockets.connect(f"{WS}{path}", additional_headers={"Cookie": cookie_hdr(s)}, open_timeout=15)


async def next_state(ws, pred=lambda d: True, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        d = json.loads(await asyncio.wait_for(ws.recv(), timeout=max(0.1, end - time.time())))
        if d.get("type") == "state" and pred(d):
            return d
    raise AssertionError("state not received")


# ---- Real 1v1 between two users: queue, match, WS logic, scoring, game end, stats ----
class TestSheepReal1v1:
    def test_full_real_match(self):
        a, b = login(*U1), login(*U2)
        a.delete(f"{API}/sheep/queue"); b.delete(f"{API}/sheep/queue")
        stats_a0 = a.get(f"{API}/sheep/stats").json()
        assert set(stats_a0) == {"played", "wins", "losses"}

        r1 = a.post(f"{API}/sheep/queue", json={"mode": "1v1", "bots": False}).json()
        assert r1["status"] == "waiting", r1
        assert r1["need"] == 2
        g = a.get(f"{API}/sheep/queue").json()
        assert g["status"] == "waiting" and g["need"] == 2 and "waited" in g
        r2 = b.post(f"{API}/sheep/queue", json={"mode": "1v1", "bots": False}).json()
        assert r2["status"] == "matched", r2
        mid = r2["match_id"]
        g = a.get(f"{API}/sheep/queue").json()
        assert g == {"status": "matched", "match_id": mid}

        info = a.get(f"{API}/sheep/match/{mid}").json()
        teams = {p["user_id"]: p["team"] for p in info["players"]}
        assert teams[a.me["user_id"]] == "A" and teams[b.me["user_id"]] == "B"
        assert info["lanes"] == 5 and info["score"] == {"A": 100, "B": 100}
        assert {int(k): v["cost"] for k, v in info["types"].items()} == {1: 10, 2: 20, 3: 30, 4: 45}

        async def run():
            wa = await ws_open(a, f"/api/ws/sheep/{mid}")
            wb = await ws_open(b, f"/api/ws/sheep/{mid}")
            # voice room accepts players
            vr = await ws_open(a, f"/api/ws/rooms/sheep_{mid}")
            pm = json.loads(await asyncio.wait_for(vr.recv(), 10))
            assert pm["type"] == "peers", pm
            await vr.close()
            d = await next_state(wa)
            if d["status"] == "countdown":
                # deploy during countdown denied
                await wa.send(json.dumps({"type": "deploy", "lane": 0, "size": 1}))
            d = await next_state(wa, lambda d: d["status"] == "playing")
            e0 = d["energy"][a.me["user_id"]]
            # big ram with 40 energy -> deny
            await wa.send(json.dumps({"type": "deploy", "lane": 0, "size": 4}))
            got_deny = False
            end = time.time() + 3
            while time.time() < end:
                m = json.loads(await asyncio.wait_for(wa.recv(), 3))
                if m.get("type") == "deny":
                    got_deny = True
                    break
            assert got_deny, "no deny for size 4 at low energy"
            d1 = await next_state(wa); t1 = time.time()
            await asyncio.sleep(1.0)
            d2 = await next_state(wa)
            regen = (d2["energy"][a.me["user_id"]] - d1["energy"][a.me["user_id"]]) / (d2["now"] - d1["now"])
            print("energy start", e0, "regen/s", regen)
            assert 7 <= regen <= 11 or d2["energy"][a.me["user_id"]] >= 100

            # push test lane 1: A Big Ram vs B Lamb -> wait energy 45 for A
            await next_state(wa, lambda d: d["energy"][a.me["user_id"]] >= 45)
            await wa.send(json.dumps({"type": "deploy", "lane": 1, "size": 4}))
            await wb.send(json.dumps({"type": "deploy", "lane": 1, "size": 1}))
            d = await next_state(wa, lambda d: any(s["push"] for s in d["sheep"] if s["lane"] == 1), timeout=10)
            bs = next(s for s in d["sheep"] if s["team"] == "B")
            d3 = await next_state(wa, lambda x: True); await asyncio.sleep(0.6)
            d4 = await next_state(wa)
            bs2 = next((s for s in d4["sheep"] if s["id"] == bs["id"]), None)
            print("B lamb y", bs["y"], "->", bs2 and bs2["y"])
            assert bs2 is None or bs2["y"] > bs["y"], "heavier A chain should push B back"

            # A spams big rams on free lanes until B score hits 0
            lane_cycle = [2, 3, 4, 0]
            i = 0
            over = None
            end = time.time() + 90
            while time.time() < end:
                d = await next_state(wa)
                if d["status"] == "over":
                    over = d
                    break
                if d["energy"][a.me["user_id"]] >= 45:
                    await wa.send(json.dumps({"type": "deploy", "lane": lane_cycle[i % 4], "size": 4}))
                    i += 1
            assert over, "match never ended"
            print("final", over["score"], over["winner"])
            assert over["score"]["B"] == 0 and over["winner"] == "A"
            ob = await next_state(wb, lambda d: d["status"] == "over")
            assert ob["winner"] == "A"
            await wa.close(); await wb.close()
        asyncio.run(run())

        time.sleep(1)
        s1 = a.get(f"{API}/sheep/stats").json()
        assert s1["played"] == stats_a0["played"] + 1 and s1["wins"] == stats_a0["wins"] + 1
        s2 = b.get(f"{API}/sheep/stats").json()
        assert s2["losses"] >= 1
        # queue no longer returns finished match
        assert a.get(f"{API}/sheep/queue").json()["status"] == "idle"


# ---- Bots / cancel / auto bot fill / 2v2 / auth ----
class TestSheepBots:
    def test_unauth(self):
        import requests
        assert requests.get(f"{API}/sheep/stats").status_code == 401
        assert requests.post(f"{API}/sheep/queue", json={"mode": "1v1"}).status_code == 401

    def test_cancel(self):
        u = new_user("sheepc")
        assert u.post(f"{API}/sheep/queue", json={"mode": "2v2"}).json()["status"] == "waiting"
        assert u.get(f"{API}/sheep/queue").json()["need"] == 4
        assert u.delete(f"{API}/sheep/queue").json()["ok"] is True
        assert u.get(f"{API}/sheep/queue").json()["status"] == "idle"

    def test_bots_2v2_immediate(self):
        u = new_user("sheepb")
        r = u.post(f"{API}/sheep/queue", json={"mode": "2v2", "bots": True}).json()
        assert r["status"] == "matched"
        info = u.get(f"{API}/sheep/match/{r['match_id']}").json()
        assert info["mode"] == "2v2" and len(info["players"]) == 4
        assert sorted(p["team"] for p in info["players"]) == ["A", "A", "B", "B"]
        assert sum(p["bot"] for p in info["players"]) == 3

        async def run():
            w = await ws_open(u, f"/api/ws/sheep/{r['match_id']}")
            d = await next_state(w, lambda d: d["status"] == "playing" and len(d["sheep"]) > 0, timeout=15)
            print("bots deployed sheep:", len(d["sheep"]))
            await w.close()
        asyncio.run(run())

    def test_auto_bot_fill_after_25s(self):
        u = new_user("sheepw")
        assert u.post(f"{API}/sheep/queue", json={"mode": "1v1"}).json()["status"] == "waiting"
        time.sleep(26)
        g = u.get(f"{API}/sheep/queue").json()
        assert g["status"] == "matched", g
        info = u.get(f"{API}/sheep/match/{g['match_id']}").json()
        assert len(info["players"]) == 2 and info["players"][1]["bot"] is True

    def test_match_404(self):
        u = new_user("sheep4")
        assert u.get(f"{API}/sheep/match/doesnotexist").status_code == 404
