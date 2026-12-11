# Treasure Box (room gifting milestones) - status, gifting progress, box open, WS events, loot rules (40 slots, 1M split)
import os, json, time, uuid, asyncio, concurrent.futures
import pytest, requests, websockets

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
WS_URL = BASE_URL.replace("https", "wss").replace("http", "ws")
ROOM_A = "bae6e3b35177463ab0cc32fa606303ee"
HOMEB_ID = "user_80e4896c1394"
STATE = {}


def login(email, pw):
    s = requests.Session()
    r = s.post(f"{BASE_URL}/api/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    return s


def register(tag):
    s = requests.Session()
    r = s.post(f"{BASE_URL}/api/auth/register", json={"email": f"test_tb_{tag}_{uuid.uuid4().hex[:6]}@test.com", "password": "Test@1234", "name": f"TEST_tb{tag}"})
    assert r.status_code == 200, r.text
    return s, r.json()["user_id"]


async def ws_collect(room_id, token, secs, sink):
    try:
        async with websockets.connect(f"{WS_URL}/api/ws/rooms/{room_id}?token={token}", open_timeout=10) as ws:
            end = time.time() + secs
            while time.time() < end:
                try:
                    m = json.loads(await asyncio.wait_for(ws.recv(), timeout=max(0.1, end - time.time())))
                    if m.get("type", "").startswith("treasure"):
                        sink.append(m)
                except asyncio.TimeoutError:
                    break
    except Exception as e:
        sink.append({"type": "ws_error", "err": str(e)})


@pytest.fixture(scope="module")
def owner():
    return login("owner@ktvroom.com", "Owner@123")


class TestTreasure:
    def test_01_status_shape(self, owner):
        assert owner.post(f"{BASE_URL}/api/rooms/{ROOM_A}/enter", json={}).status_code == 200
        r = owner.get(f"{BASE_URL}/api/rooms/{ROOM_A}/treasure")
        assert r.status_code == 200
        d = r.json()
        for k in ("progress", "target", "prev", "next_in", "opened", "active", "last"):
            assert k in d
        assert d["target"] == 3_000_000 + 7_000_000 * d["opened"]
        assert d["prev"] == (3_000_000 + 7_000_000 * (d["opened"] - 1) if d["opened"] else 0)
        assert d["next_in"] == max(0, d["target"] - d["progress"])
        assert d["opened"] >= 1
        STATE["before"] = d
        print("before", {k: d[k] for k in ("progress", "target", "opened", "next_in")})

    def test_02_404_unknown_room(self, owner):
        assert owner.get(f"{BASE_URL}/api/rooms/nope_room_x/treasure").status_code == 404

    def test_03_gift_increments_progress(self, owner):
        b = STATE["before"]
        r = owner.post(f"{BASE_URL}/api/rooms/{ROOM_A}/gift", json={"gift_id": "vg_5", "to_user_id": HOMEB_ID, "count": 1})
        assert r.status_code == 200, r.text
        d = owner.get(f"{BASE_URL}/api/rooms/{ROOM_A}/treasure").json()
        assert d["progress"] - b["progress"] == 500_000
        STATE["before"] = d

    def test_04_open_box_and_ws_events(self, owner):
        # second room for banner (created by TEST_ user)
        sb, uid_b = register("roomb")
        r = sb.post(f"{BASE_URL}/api/rooms", json={"name": "TEST_TreasureB", "mode": "chat"})
        assert r.status_code == 200, r.text
        room_b = r.json()["room_id"]
        STATE["room_b"], STATE["user_b"] = room_b, uid_b
        assert sb.post(f"{BASE_URL}/api/rooms/{room_b}/enter", json={}).status_code == 200
        tok_b = sb.cookies.get("access_token")
        tok_a = owner.cookies.get("access_token")
        d = STATE["before"]
        assert d["active"] is None, "a box is already active; wait 60s"
        need = -(-d["next_in"] // 500_000)
        print("gifts needed", need)
        sink_a, sink_b = [], []

        async def run():
            ta = asyncio.create_task(ws_collect(ROOM_A, tok_a, 25, sink_a))
            tb = asyncio.create_task(ws_collect(room_b, tok_b, 25, sink_b))
            await asyncio.sleep(2)
            loop = asyncio.get_running_loop()
            for _ in range(need):
                rr = await loop.run_in_executor(None, lambda: owner.post(f"{BASE_URL}/api/rooms/{ROOM_A}/gift", json={"gift_id": "vg_5", "to_user_id": HOMEB_ID, "count": 1}))
                assert rr.status_code == 200, rr.text
            await asyncio.sleep(3)
            STATE["loot_tasks"] = None
            await ta; await tb
        t0 = time.time()
        asyncio.run(run())
        st = owner.get(f"{BASE_URL}/api/rooms/{ROOM_A}/treasure").json()
        print("after", {k: st[k] for k in ("progress", "target", "opened", "next_in")}, "active", bool(st["active"]))
        assert st["opened"] == d["opened"] + 1
        assert st["target"] == 3_000_000 + 7_000_000 * st["opened"]
        a = st["active"]
        assert a and a["slots"] == 40 and a["left"] == 40 and a["prize"] == 1_000_000
        assert 50 <= a["ends_at"] - t0 <= 61 + 30
        STATE["box"] = a
        print("WS A:", [m["type"] for m in sink_a], "WS B:", [m["type"] for m in sink_b])
        assert any(m["type"] == "treasure_open" and m["box"]["box_id"] == a["box_id"] for m in sink_a)
        ban = [m for m in sink_b if m["type"] == "treasure_banner"]
        assert ban and ban[0]["room_id"] == ROOM_A and ban[0]["room_name"]
        assert not any(m["type"] == "treasure_banner" for m in sink_a)

    def test_05_loot_40_users(self, owner):
        box = STATE["box"]
        users = [register(f"l{i}") for i in range(41)]
        STATE["looters"] = [u for _, u in users]
        before = {u: s.get(f"{BASE_URL}/api/auth/me").json()["coins"] for s, u in users}
        sink = []

        def loot(s):
            return s.post(f"{BASE_URL}/api/rooms/{ROOM_A}/treasure/{box['box_id']}/loot")

        async def run():
            t = asyncio.create_task(ws_collect(ROOM_A, owner.cookies.get("access_token"), 12, sink))
            await asyncio.sleep(1.5)
            loop = asyncio.get_running_loop()
            with concurrent.futures.ThreadPoolExecutor(20) as ex:
                res = await asyncio.gather(*[loop.run_in_executor(ex, loot, s) for s, _ in users])
            await t
            return res
        res = asyncio.run(run())
        ok = [r for r in res if r.status_code == 200]
        bad = [r for r in res if r.status_code != 200]
        print("ok", len(ok), "bad", [(r.status_code, r.text) for r in bad])
        assert len(ok) == 40 and len(bad) == 1
        assert bad[0].status_code == 400 and "taken" in bad[0].text
        total = sum(r.json()["amount"] for r in ok)
        assert total == 1_000_000, total
        assert all(r.json()["amount"] >= 1 for r in ok)
        assert sorted(r.json()["left"] for r in ok) == list(range(40))
        # coin credit
        for (s, u), r in zip(users, res):
            if r.status_code == 200:
                assert s.get(f"{BASE_URL}/api/auth/me").json()["coins"] == before[u] + r.json()["amount"]
        loots = [m for m in sink if m["type"] == "treasure_loot"]
        print("ws loot events", len(loots))
        assert len(loots) == 40
        # second loot -> already looted
        s0 = next(s for (s, u), r in zip(users, res) if r.status_code == 200)
        r2 = s0.post(f"{BASE_URL}/api/rooms/{ROOM_A}/treasure/{box['box_id']}/loot")
        assert r2.status_code == 400 and "already" in r2.text.lower()
        st = s0.get(f"{BASE_URL}/api/rooms/{ROOM_A}/treasure").json()
        assert st["active"]["left"] == 0 and st["active"]["looted"] is True and st["active"]["mine"]
        assert len(st["active"]["top"]) == 40
        amts = [x["amount"] for x in st["active"]["top"]]
        assert amts == sorted(amts, reverse=True)

    def test_06_404_unknown_box(self, owner):
        assert owner.post(f"{BASE_URL}/api/rooms/{ROOM_A}/treasure/doesnotexist/loot").status_code == 404

    def test_07_closed_after_60s(self, owner):
        box = STATE["box"]
        wait = box["ends_at"] - time.time() + 1.5
        if wait > 0:
            time.sleep(wait)
        s, u = register("late")
        STATE["looters"].append(u)
        r = s.post(f"{BASE_URL}/api/rooms/{ROOM_A}/treasure/{box['box_id']}/loot")
        assert r.status_code == 400 and "closed" in r.text.lower(), r.text
        st = owner.get(f"{BASE_URL}/api/rooms/{ROOM_A}/treasure").json()
        assert st["active"] is None and st["last"]["box_id"] == box["box_id"] and len(st["last"]["top"]) == 40
        assert st["prev"] == 3_000_000 + 7_000_000 * (st["opened"] - 1)
