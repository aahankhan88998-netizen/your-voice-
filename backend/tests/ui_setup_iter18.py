# UI setup iter18 (battle mode): host user + TEST room + 2 seated users. usage: python ui_setup_iter18.py
import json
import sys
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room

host = new_user("ui18host")
rid = new_room(host, name="TEST_ui18_battle")
host.post(f"{API}/rooms/{rid}/enter", json={})
ids = []
for i, p in enumerate(("ui18a", "ui18b")):
    u = new_user(p)
    u.post(f"{API}/rooms/{rid}/enter", json={})
    u.post(f"{API}/rooms/{rid}/seat/take", json={"index": i + 1})
    req = [q for q in host.get(f"{API}/rooms/{rid}/state").json()["requests"] if q["user_id"] == u.me["user_id"]][0]
    host.post(f"{API}/rooms/{rid}/requests/{req['id']}/approve")
    ids.append(u.me["user_id"])
print(json.dumps({"host_email": host.email, "rid": rid, "a": ids[0], "b": ids[1]}))
