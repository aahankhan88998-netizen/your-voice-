# UI helper iter25: fresh CP pair seated on mic 1&2 in a host room, keep presence alive. usage: python ui_keepalive_iter25.py 120
import json, sys, time
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room
dur = int(sys.argv[1]) if len(sys.argv) > 1 else 120
host = new_user("ui25host")
rid = new_room(host, name="TEST_ui25_cp")
host.post(f"{API}/rooms/{rid}/enter", json={})
a, b = new_user("ui25a"), new_user("ui25b")
a.post(f"{API}/cp/request/{b.me['user_id']}")
b.post(f"{API}/cp/{b.get(f'{API}/cp/me').json()['incoming'][0]['id']}/accept")
for i, u in enumerate((a, b)):
    u.post(f"{API}/rooms/{rid}/enter", json={})
    u.post(f"{API}/rooms/{rid}/seat/take", json={"index": i + 1})
    req = [q for q in host.get(f"{API}/rooms/{rid}/state").json()["requests"] if q["user_id"] == u.me["user_id"]][0]
    host.post(f"{API}/rooms/{rid}/requests/{req['id']}/approve")
json.dump({"host": host.email, "rid": rid}, open("/tmp/ui25.json", "w"))
end = time.time() + dur
while time.time() < end:
    for s in (host, a, b):
        try: s.get(f"{API}/rooms/{rid}/state", timeout=10)
        except Exception: pass
    time.sleep(5)
