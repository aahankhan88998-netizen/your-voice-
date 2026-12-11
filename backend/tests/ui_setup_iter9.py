# UI setup for iter9: TEST_ users A (room owner) + B, chat room by A, dev session, set UPI + VIP1 price -> /tmp/ui9.json
import copy
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
import requests
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room
from pymongo import MongoClient
from dotenv import load_dotenv

load_dotenv("/app/backend/.env")
DB = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
a, b = new_user("ui9A"), new_user("ui9B")
chat = new_room(a, "chat", "TEST_ui9_chat")
dev = DB.users.find_one({"email": "aahankhan88998@gmail.com"})
tok = "test_session_ui9_" + uuid.uuid4().hex
DB.user_sessions.insert_one({"user_id": dev["user_id"], "session_token": tok, "expires_at": datetime.now(timezone.utc) + timedelta(hours=3), "created_at": datetime.now(timezone.utc)})
s = requests.Session()
s.headers["Authorization"] = f"Bearer {tok}"
cur = s.get(f"{API}/dev/settings").json()
p = {k: copy.deepcopy(cur.get(k)) for k in ("welcome_coins", "welcome_message", "welcome_frame", "welcome_entry", "vip_levels", "wealth_levels", "charm_levels")}
p["vip_levels"][0]["price_inr"] = 11
p["upi_id"], p["upi_name"] = "testupi9@okaxis", "TEST Payee"
print(s.put(f"{API}/dev/settings", json=p).status_code)
json.dump({"a": a.email, "b": b.email, "pw": "Test@1234", "a_id": a.me["user_id"], "b_id": b.me["user_id"], "a_did": a.me["display_id"], "b_did": b.me["display_id"],
           "chat": chat, "dev_tok": tok}, open("/tmp/ui9.json", "w"))
print(open("/tmp/ui9.json").read())
