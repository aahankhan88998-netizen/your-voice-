# UI setup for iter6: sender S (host, many coins), receiver R seated, uploader candidate U, dev session, lucky gift -> /tmp/ui6.json
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room, track
from pymongo import MongoClient
from dotenv import load_dotenv
import requests

load_dotenv("/app/backend/.env")
DB = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
s, r, u = new_user("ui6S"), new_user("ui6R"), new_user("ui6U")
DB.users.update_one({"user_id": s.me["user_id"]}, {"$set": {"coins": 1_000_000}})
rid = new_room(s, "chat", "TEST_ui6_room")
s.post(f"{API}/rooms/{rid}/enter", json={})
r.post(f"{API}/rooms/{rid}/enter", json={})
print(s.post(f"{API}/rooms/{rid}/invite", json={"user_id": r.me["user_id"], "index": 1}).text)
print(r.post(f"{API}/rooms/{rid}/invite/accept").text)
print(s.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0}).text)
# notifications for S
r.post(f"{API}/users/{s.me['user_id']}/follow")
r.get(f"{API}/users/{s.me['user_id']}")
r.post(f"{API}/dm/{s.me['user_id']}", json={"text": "TEST hello"})
dev = DB.users.find_one({"email": "aahankhan88998@gmail.com"})
tok = "test_session_ui6_" + uuid.uuid4().hex
DB.user_sessions.insert_one({"user_id": dev["user_id"], "session_token": tok, "expires_at": datetime.now(timezone.utc) + timedelta(hours=3), "created_at": datetime.now(timezone.utc)})
ds = requests.Session(); ds.headers["Authorization"] = f"Bearer {tok}"
g = ds.post(f"{API}/dev/lucky-gifts", data={"name": "TEST_ui6_lucky", "price": "1", "return_pct": "500"}).json()
json.dump({"s": s.email, "r": r.email, "u": u.email, "pw": "Test@1234", "s_id": s.me["user_id"], "r_id": r.me["user_id"], "u_id": u.me["user_id"],
           "s_did": s.me["display_id"], "r_did": r.me["display_id"], "u_did": u.me["display_id"], "rid": rid, "dev_tok": tok, "lucky": g["gift_id"]},
          open("/tmp/ui6.json", "w"))
print(open("/tmp/ui6.json").read())
