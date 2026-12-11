# UI setup for video entry tests: viewer user (1.2M coins) + room; entrant users with ventry2 equipped
import json, sys
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, track
import os
from pymongo import MongoClient
from dotenv import load_dotenv
load_dotenv("/app/backend/.env")
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
v = new_user("veui")
db.users.update_one({"user_id": v.me["user_id"]}, {"$set": {"coins": 1_200_000}})
rid = v.post(f"{API}/rooms", json={"name": "TEST_ventry_ui", "mode": "chat"}).json()["room_id"]
track("room", rid)
ents = []
for i in range(2):
    e = new_user(f"veent{i}")
    db.users.update_one({"user_id": e.me["user_id"]}, {"$set": {"coins": 900_000, "name": f"TEST_Entrant{i}"}})
    assert e.post(f"{API}/entry-effects/ventry2/buy").status_code == 200
    ents.append({"email": e.email})
print(json.dumps({"viewer": v.email, "room": rid, "entrants": ents}))
