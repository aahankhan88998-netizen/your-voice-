# UI setup iter21 battle: host H + battle room; A,B,G entered (unseated), G has coins; keepalive. usage: python ui_setup_iter21_battle.py <seconds>
import json
import os
import sys
import time
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room
from pymongo import MongoClient
from dotenv import load_dotenv

load_dotenv("/app/backend/.env")
mdb = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
h = new_user("ui21bh")
rid = new_room(h, "chat", "TEST_ui21_battle")
h.post(f"{API}/rooms/{rid}/enter", json={})
h.patch(f"{API}/rooms/{rid}", json={"mode": "battle"})
h.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0})
a, b, g = new_user("ui21ba"), new_user("ui21bb"), new_user("ui21bg")
for u in (a, b, g):
    u.post(f"{API}/rooms/{rid}/enter", json={})
mdb.users.update_one({"user_id": g.me["user_id"]}, {"$set": {"coins": 100000}})
sl = h.get(f"{API}/songs").json()
print(json.dumps({"rid": rid, "h": h.email, "a": a.email, "b": b.email, "g": g.email, "a_id": a.me["user_id"], "b_id": b.me["user_id"],
                  "a_disp": a.me.get("display_id"), "b_disp": b.me.get("display_id"), "song1": sl[1]["song_id"]}), flush=True)
end = time.time() + (int(sys.argv[1]) if len(sys.argv) > 1 else 0)
while time.time() < end:
    for s in (h, a, b, g):
        s.get(f"{API}/rooms/{rid}/state")
    time.sleep(8)
