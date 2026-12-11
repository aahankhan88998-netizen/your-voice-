# UI setup iter19 (battle singing): host + TEST chat room + A,B seated + battle started. usage: python ui_setup_iter19.py
import json
import sys
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room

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
r = host.post(f"{API}/rooms/{rid}/battle/start", json={"a_user_id": us[0].me["user_id"], "b_user_id": us[1].me["user_id"]})
print(json.dumps({"host_email": host.email, "rid": rid, "a_email": us[0].email, "b_email": us[1].email, "a": us[0].me["user_id"], "b": us[1].me["user_id"], "start": r.status_code}))
