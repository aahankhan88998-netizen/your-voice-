# Iter36 UI setup: create/delete a TEST_ lucky gift via a temporary developer session (cleaned up)
import os, sys, uuid, requests
from datetime import datetime, timezone, timedelta
from pymongo import MongoClient

API = os.environ["REACT_APP_BACKEND_URL"].rstrip("/") + "/api"
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
if sys.argv[1] == "create":
    u = db.users.find_one({"email": "aahankhan88998@gmail.com"}, {"_id": 0, "user_id": 1})
    tok = "test_i36ui_" + uuid.uuid4().hex
    db.user_sessions.insert_one({"user_id": u["user_id"], "session_token": tok, "expires_at": datetime.now(timezone.utc) + timedelta(minutes=10), "created_at": "x"})
    r = requests.post(f"{API}/dev/lucky-gifts", data={"name": "TEST_LuckyUI", "price": "10", "return_pct": "75"}, headers={"Authorization": f"Bearer {tok}"})
    db.user_sessions.delete_one({"session_token": tok})
    print(r.status_code, r.json().get("gift_id"))
else:
    print(db.lucky_gifts.delete_one({"gift_id": sys.argv[2], "name": "TEST_LuckyUI"}).deleted_count)
