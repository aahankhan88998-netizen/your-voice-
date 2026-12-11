# UI setup for iter8: TEST_ users A (room owner) + B, chat room + singing room by A, dev session -> /tmp/ui8.json
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room
from pymongo import MongoClient
from dotenv import load_dotenv

load_dotenv("/app/backend/.env")
DB = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
a, b = new_user("ui8A"), new_user("ui8B")
chat = new_room(a, "chat", "TEST_ui8_chat")
sing = new_room(a, "singing", "TEST_ui8_sing")
dev = DB.users.find_one({"email": "aahankhan88998@gmail.com"})
tok = "test_session_ui8_" + uuid.uuid4().hex
DB.user_sessions.insert_one({"user_id": dev["user_id"], "session_token": tok, "expires_at": datetime.now(timezone.utc) + timedelta(hours=3), "created_at": datetime.now(timezone.utc)})
json.dump({"a": a.email, "b": b.email, "pw": "Test@1234", "a_id": a.me["user_id"], "b_id": b.me["user_id"], "a_did": a.me["display_id"], "b_did": b.me["display_id"],
           "chat": chat, "sing": sing, "dev_tok": tok}, open("/tmp/ui8.json", "w"))
print(open("/tmp/ui8.json").read())
