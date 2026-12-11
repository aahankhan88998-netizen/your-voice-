# UI setup iter21 (room role tags + volume): room X (owner H, admin D, user U seated + chatting), room Y (owner Y2; H & D enter). usage: python ui_setup_iter21.py
import json
import sys
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room

h, d, u, y2 = new_user("ui21host"), new_user("ui21adm"), new_user("ui21usr"), new_user("ui21yown")
rx = new_room(h, "chat", "TEST_ui21_roomX")
ry = new_room(y2, "chat", "TEST_ui21_roomY")
for s in (h, d, u):
    s.post(f"{API}/rooms/{rx}/enter", json={})
r = h.post(f"{API}/rooms/{rx}/users/{d.me['user_id']}/admin")
assert r.status_code == 200, r.text
h.post(f"{API}/rooms/{rx}/seat/take", json={"index": 0})
d.post(f"{API}/rooms/{rx}/seat/take", json={"index": 1})
u.post(f"{API}/rooms/{rx}/seat/take", json={"index": 2})
for s, t in ((h, "hello from owner"), (d, "hello from admin"), (u, "hello from user")):
    s.post(f"{API}/rooms/{rx}/chat", json={"text": t})
for s in (y2, h, d):
    s.post(f"{API}/rooms/{ry}/enter", json={})
y2.post(f"{API}/rooms/{ry}/seat/take", json={"index": 0})
h.post(f"{API}/rooms/{ry}/seat/take", json={"index": 1})
h.post(f"{API}/rooms/{ry}/chat", json={"text": "H visiting Y"})
print(json.dumps({"rx": rx, "ry": ry, "h": h.email, "d": d.email, "u": u.email, "y2": y2.email,
                  "h_id": h.me["user_id"], "d_id": d.me["user_id"], "u_id": u.me["user_id"]}), flush=True)
# keep seats alive (presence goes stale after 30s): python ui_setup_iter21.py <seconds>
import time
end = time.time() + int(sys.argv[1]) if len(sys.argv) > 1 else 0
while time.time() < end:
    for s in (h, d, u):
        s.get(f"{API}/rooms/{rx}/state")
    for s in (y2, h):
        s.get(f"{API}/rooms/{ry}/state")
    time.sleep(8)
