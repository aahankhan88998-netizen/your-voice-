# UI setup iter20 (battle redesign): host + TEST singing room, users A,B entered (unseated). usage: python ui_setup_iter20.py
import json
import os
import sys
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room
from pymongo import MongoClient
from dotenv import load_dotenv

load_dotenv("/app/backend/.env")
mdb = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
host = new_user("ui20host")
rid = new_room(host, "singing", "TEST_ui20_battle")
host.post(f"{API}/rooms/{rid}/enter", json={})
a, b, g = new_user("ui20a"), new_user("ui20b"), new_user("ui20g")
for u in (a, b, g):
    u.post(f"{API}/rooms/{rid}/enter", json={})
mdb.users.update_one({"user_id": g.me["user_id"]}, {"$set": {"coins": 100000}})
songs = host.get(f"{API}/songs").json()
songs = songs if isinstance(songs, list) else songs.get("songs", songs.get("items", []))
print(json.dumps({"rid": rid, "host": host.email, "a": a.email, "b": b.email, "g": g.email,
                  "a_id": a.me["user_id"], "b_id": b.me["user_id"], "song1": songs[1]["song_id"]}))
