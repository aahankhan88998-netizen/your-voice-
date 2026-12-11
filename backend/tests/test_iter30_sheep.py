# Sheep Fight iter30 — random next sheep, 5s cooldown, server-ignores-size, speed, bot cooldown, emote 60 chars, party/invite
import asyncio
import json
import time
import pytest
import websockets
from tests.conftest import API, BASE_URL, login, new_user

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


def is_state(pred=lambda d: True):
    return lambda d: d.get("type") == "state" and pred(d)


COST = {1: 10, 2: 20, 3: 30, 4: 45}


# ---- Random next sheep, cooldown, server ignores client size, speed, bot cooldown ----
class TestSheepRandomCooldown:
    def test_next_cooldown_speed(self):
        u = new_user("sh30")
        uid = u.me["user_id"]
        r = u.post(f"{API}/sheep/queue", json={"mode": "1v1", "bots": True}).json()
        mid = r["match_id"]

        async def run():
            w = await ws_open(u, mid)
            d = await recv(w, is_state(lambda d: d["status"] == "playing"))
            assert uid in d["next"] and d["next"][uid] in (1, 2, 3, 4)
            # wait for energy enough for whatever next is
            d = await recv(w, is_state(lambda d: d["energy"][uid] >= COST[d["next"][uid]]), 15)
            nxt = d["next"][uid]
            fake = 1 if nxt == 4 else 4
            my_ids = {s["id"] for s in d["sheep"]}
            await w.send(json.dumps({"type": "deploy", "lane": 2, "size": fake}))
            d2 = await recv(w, is_state(lambda x: any(s["team"] == "A" and s["id"] not in my_ids for s in x["sheep"])), 5)
            sp = next(s for s in d2["sheep"] if s["team"] == "A" and s["id"] not in my_ids)
            print("next", nxt, "client size", fake, "spawned", sp["size"])
            assert sp["size"] == nxt, "server must use its own next, not client size"
            assert 4.0 <= d2["cooldown"].get(uid, 0) <= 5.0, d2["cooldown"]
            # deploy during cooldown -> deny
            await w.send(json.dumps({"type": "deploy", "lane": 0, "size": 1}))
            dn = await recv(w, lambda x: x.get("type") == "deny", 3)
            assert dn["type"] == "deny"
            # speed: track spawned sheep while unopposed
            s1 = await recv(w, is_state())
            a = next((s for s in s1["sheep"] if s["id"] == sp["id"]), None)
            await asyncio.sleep(2)
            s2 = await recv(w, is_state())
            b = next((s for s in s2["sheep"] if s["id"] == sp["id"]), None)
            if a and b and not b["push"]:
                v = (b["y"] - a["y"]) / (s2["now"] - s1["now"])
                print("speed", v)
                assert 5.5 <= v <= 8.5, v
            # bot cooldown: B spawns at least ~5s apart; observe 25s
            b_spawn = {}
            pre = {s["id"] for s in (await recv(w, is_state()))["sheep"]}
            end = time.time() + 25
            while time.time() < end:
                st = await recv(w, is_state())
                for s in st["sheep"]:
                    if s["team"] == "B" and s["id"] not in b_spawn and s["id"] not in pre:
                        b_spawn[s["id"]] = st["now"]
            ts = sorted(b_spawn.values())
            gaps = [round(y - x, 2) for x, y in zip(ts, ts[1:])]
            print("bot spawn gaps", gaps)
            assert len(ts) >= 2
            assert all(g >= 4.8 for g in gaps), gaps
            await w.close()
        asyncio.run(run())


# ---- Pushed-out sheep removal (in-process unit test of loop) ----
class TestPushedOut:
    def test_pushed_out_removed_no_score(self):
        import sys
        sys.path.insert(0, "/app/backend")
        import server as S

        async def run():
            t = time.time()
            m = {"id": "TEST_unit", "mode": "1v1", "players": [], "score": {"A": 100, "B": 100}, "status": "playing",
                 "starts": t, "ends": t + 999, "seq": 2, "bot_next": {}, "next": {}, "cooldown": {}, "energy": {},
                 "sheep": [{"id": 1, "lane": 0, "team": "A", "size": 1, "w": 1, "y": -1.5, "by": "x"},
                           {"id": 2, "lane": 1, "team": "B", "size": 1, "w": 1, "y": 101.5, "by": "y"}]}
            # put them in a pushed-back situation: A sheep is pushed by heavy B
            m["sheep"].append({"id": 3, "lane": 0, "team": "B", "size": 4, "w": 5, "y": -1.5 + (S.sheep_len(1) + S.sheep_len(5)) / 2, "by": "y"})
            m["sheep"].append({"id": 4, "lane": 1, "team": "A", "size": 4, "w": 5, "y": 101.5 - (S.sheep_len(1) + S.sheep_len(5)) / 2, "by": "x"})
            S.SHEEP_MATCHES["TEST_unit"] = m
            task = asyncio.create_task(S.sheep_loop("TEST_unit"))
            await asyncio.sleep(1.2)
            ids = {s["id"] for s in m["sheep"]}
            score = dict(m["score"])
            m["status"] = "over"
            task.cancel()
            S.SHEEP_MATCHES.pop("TEST_unit", None)
            return ids, score
        ids, score = asyncio.run(run())
        print("remaining", ids, "score", score)
        assert 1 not in ids and 2 not in ids
        assert score == {"A": 75, "B": 75}, "only the rams (dmg 25) may score; pushed-out lambs (dmg 5) must not"


# ---- Emote ----
class TestSheepEmote:
    def test_emote_e3d_and_60(self):
        u = new_user("sh30e")
        mid = u.post(f"{API}/sheep/queue", json={"mode": "1v1", "bots": True}).json()["match_id"]

        async def run():
            w = await ws_open(u, mid)
            await w.send(json.dumps({"type": "emote", "emote": "[[e3d:party-popper]]"}))
            e = await recv(w, lambda d: d.get("type") == "emote", 5)
            assert e["emote"] == "[[e3d:party-popper]]" and e["from"] == u.me["user_id"]
            await w.send(json.dumps({"type": "emote", "emote": "x" * 80}))
            e = await recv(w, lambda d: d.get("type") == "emote", 5)
            assert len(e["emote"]) == 60
            await w.close()
        asyncio.run(run())


# ---- Party / invite / start ----
class TestSheepParty:
    def test_party_1v1_flow(self):
        h, f, x = new_user("shph"), new_user("shpf"), new_user("shpx")
        p = h.post(f"{API}/sheep/party", json={"mode": "1v1"}).json()
        pid = p["party_id"]
        assert p["mode"] == "1v1" and p["need"] == 2 and p["host"] == h.me["user_id"] and len(p["members"]) == 1 and p["match_id"] is None
        assert f.get(f"{API}/sheep/party/{pid}").status_code == 200
        assert f.get(f"{API}/sheep/party/nope").status_code == 404
        # invite -> DM
        assert h.post(f"{API}/sheep/party/{pid}/invite", json={"user_ids": [f.me["user_id"]]}).json()["ok"] is True
        th = f.get(f"{API}/dm/{h.me['user_id']}").json()
        assert any(m["text"] == f"[[sheep:{pid}|1v1]]" for m in th["messages"])
        inbox = f.get(f"{API}/inbox").json()
        print("inbox last_text", [c["last_text"] for c in inbox])
        # join
        j = f.post(f"{API}/sheep/party/{pid}/join").json()
        assert len(j["members"]) == 2
        assert len(f.post(f"{API}/sheep/party/{pid}/join").json()["members"]) == 2  # idempotent
        r = x.post(f"{API}/sheep/party/{pid}/join")
        assert r.status_code == 400
        assert f.post(f"{API}/sheep/party/{pid}/start").status_code == 403
        s = h.post(f"{API}/sheep/party/{pid}/start").json()
        mid = s["match_id"]
        assert mid
        assert f.get(f"{API}/sheep/party/{pid}").json()["match_id"] == mid
        info = h.get(f"{API}/sheep/match/{mid}").json()
        teams = {pl["user_id"]: pl["team"] for pl in info["players"]}
        assert teams[h.me["user_id"]] == "A" and teams[f.me["user_id"]] == "B"
        assert f.get(f"{API}/sheep/queue").json() == {"status": "matched", "match_id": mid}

    def test_party_2v2_same_team_and_leave(self):
        h, f = new_user("shp2h"), new_user("shp2f")
        pid = h.post(f"{API}/sheep/party", json={"mode": "2v2"}).json()["party_id"]
        f.post(f"{API}/sheep/party/{pid}/join")
        mid = h.post(f"{API}/sheep/party/{pid}/start").json()["match_id"]
        info = h.get(f"{API}/sheep/match/{mid}").json()
        assert len(info["players"]) == 4
        teams = {pl["user_id"]: pl["team"] for pl in info["players"]}
        assert teams[h.me["user_id"]] == "A" and teams[f.me["user_id"]] == "A"
        assert sum(pl["bot"] for pl in info["players"]) == 2
        # leave: member leaves, host leaves -> party gone
        h2, f2 = new_user("shplh"), new_user("shplf")
        pid2 = h2.post(f"{API}/sheep/party", json={"mode": "2v2"}).json()["party_id"]
        f2.post(f"{API}/sheep/party/{pid2}/join")
        assert f2.post(f"{API}/sheep/party/{pid2}/leave").json()["ok"] is True
        assert len(h2.get(f"{API}/sheep/party/{pid2}").json()["members"]) == 1
        h2.post(f"{API}/sheep/party/{pid2}/leave")
        assert h2.get(f"{API}/sheep/party/{pid2}").status_code == 404

    def test_party_unauth(self):
        import requests
        assert requests.post(f"{API}/sheep/party", json={"mode": "1v1"}).status_code == 401
