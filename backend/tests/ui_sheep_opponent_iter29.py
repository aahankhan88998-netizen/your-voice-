# Helper for UI test: grp_t2 queues 1v1 (team A), connects WS and spams Big Rams until match ends
import asyncio, json, sys, time
sys.path.insert(0, "/app/backend")
from tests.conftest import API
from tests.test_iter29_sheep_fight import login, ws_open, next_state

async def main():
    s = login("grp_t2@test.com", "Test@1234")
    s.delete(f"{API}/sheep/queue")
    v = login("ventry_t1@test.com", "Test@1234")
    v.delete(f"{API}/sheep/queue")
    r = s.post(f"{API}/sheep/queue", json={"mode": "1v1"}).json()
    print("grp queued first (team A)", r, flush=True)
    t0 = time.time()
    while v.get(f"{API}/sheep/queue").json().get("status") != "matched" and time.time() - t0 < 150:
        await asyncio.sleep(0.5)
    r = s.get(f"{API}/sheep/queue").json()
    print("matched", r, flush=True)
    w = await ws_open(s, f"/api/ws/sheep/{r['match_id']}")
    i = 0
    deadline = time.time() + 200
    while time.time() < deadline:
        d = await next_state(w)
        if d["status"] == "over":
            print("over", d["score"], d["winner"], flush=True)
            break
        if d["status"] == "playing" and d["energy"][s.me["user_id"]] >= 45:
            await w.send(json.dumps({"type": "deploy", "lane": [1, 2, 3][i % 3], "size": 4}))
            i += 1
    await w.close()

asyncio.run(main())
