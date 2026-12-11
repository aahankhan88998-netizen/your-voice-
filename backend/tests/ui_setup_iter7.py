# UI setup for iter7: TEST_ family (A owner, B,C members), singer S, dev session + TEST_ BGM -> /tmp/ui7.json
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, track
from pymongo import MongoClient
from dotenv import load_dotenv
import requests

load_dotenv("/app/backend/.env")
DB = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
a, b, c, s = new_user("ui7A"), new_user("ui7B"), new_user("ui7C"), new_user("ui7S")
fid = a.post(f"{API}/families", json={"name": "TEST_UI7Fam", "slogan": "TEST slogan"}).json()["family_id"]
track("family", fid)
for u in (b, c):
    u.post(f"{API}/families/{fid}/join")
    a.post(f"{API}/families/{fid}/requests/{u.me['user_id']}/approve")
print("B checkin", b.post(f"{API}/families/{fid}/checkin").json()["bonus"])
dev = DB.users.find_one({"email": "aahankhan88998@gmail.com"})
tok = "test_session_ui7_" + uuid.uuid4().hex
DB.user_sessions.insert_one({"user_id": dev["user_id"], "session_token": tok, "expires_at": datetime.now(timezone.utc) + timedelta(hours=3), "created_at": datetime.now(timezone.utc)})
ds = requests.Session(); ds.headers["Authorization"] = f"Bearer {tok}"
mp3 = a.get(f"{API}/songs/sample_safar/audio").content[:300000]
bg = ds.post(f"{API}/dev/bgm", data={"name": "TEST_ui7_bgm"}, files={"audio": ("b.mp3", mp3, "audio/mpeg")}).json()
json.dump({"a": a.email, "b": b.email, "c": c.email, "s": s.email, "pw": "Test@1234", "fid": fid,
           "b_did": b.me["display_id"], "a_did": a.me["display_id"], "dev_tok": tok, "bgm": bg["bgm_id"]}, open("/tmp/ui7.json", "w"))
print(open("/tmp/ui7.json").read())
