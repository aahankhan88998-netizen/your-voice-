# UI helper iter19: setup battle room and keep A/B presence alive (polls state every 5s for N seconds). usage: python ui_keepalive_iter19.py 240
import json
import sys
import time
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room

dur = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 240
host = new_user("ui19host")
rid = new_room(host, name="TEST_ui19_battle")
host.post(f"{API}/rooms/{rid}/enter", json={})
us = []
for i, p in enumerate(("ui19a", "ui19b")):
    u = new_user(p)
    u.post(f"{API}/rooms/{rid}/enter", json={})
    u.post(f"{API}/rooms/{rid}/seat/take", json={"index": i + 1})
    req = [q for q in host.get(f"{API}/rooms/{rid}/state").json()["requests"] if q["user_id"] == u.me["user_id"]][0]
    host.post(f"{API}/rooms/{rid}/requests/{req['id']}/approve")
    us.append(u)
r = host.post(f"{API}/rooms/{rid}/battle/start", json={"a_user_id": us[0].me["user_id"], "b_user_id": us[1].me["user_id"]}) if "nostart" not in sys.argv else None
with open("/tmp/ui19.json", "w") as f:
    json.dump({"host_email": host.email, "rid": rid, "a_email": us[0].email, "b_email": us[1].email, "a": us[0].me["user_id"], "b": us[1].me["user_id"], "start": r and r.status_code}, f)
end = time.time() + dur
while time.time() < end:
    for s in (host, *us):
        try:
            s.get(f"{API}/rooms/{rid}/state", timeout=10)
        except Exception:
            pass
    time.sleep(5)
