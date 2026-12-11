# UI setup iter23: host H seated in TEST room; entrant E owns ventry1 (equipped). keeps seats alive for N seconds
import json, os, sys, time
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room
from pymongo import MongoClient
from dotenv import load_dotenv
load_dotenv("/app/backend/.env")
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
h, e = new_user("ui23host"), new_user("ui23ent")
rid = new_room(h, "chat", "TEST_ui23_room")
h.post(f"{API}/rooms/{rid}/enter", json={})
h.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0})
db.users.update_one({"user_id": e.me["user_id"]}, {"$set": {"coins": 600000, "name": "TEST_Entrant23"}})
assert e.post(f"{API}/entry-effects/ventry1/buy").status_code == 200
print(json.dumps({"rid": rid, "h": h.email, "h_did": h.me.get("display_id"), "e": e.email}), flush=True)
end = time.time() + (int(sys.argv[1]) if len(sys.argv) > 1 else 0)
while time.time() < end:
    h.get(f"{API}/rooms/{rid}/state")
    time.sleep(8)
