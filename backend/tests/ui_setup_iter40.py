# Iteration 40 UI setup: creates inviter (pinged) + new user (no ping, browser will ping) + old user; prints JSON
import json, os, uuid, requests
from datetime import datetime, timedelta, timezone
from pymongo import MongoClient

BASE = open("/app/frontend/.env").read().split("REACT_APP_BACKEND_URL=")[1].split()[0].rstrip("/")
API = f"{BASE}/api"
env = dict(l.strip().split("=", 1) for l in open("/app/backend/.env") if "=" in l)
db = MongoClient(env["MONGO_URL"].strip('"'))[env["DB_NAME"].strip('"')]
run = uuid.uuid4().hex[:6]
out = {}
for tag in ("uiinv", "uinew", "uiold"):
    s = requests.Session()
    email = f"test_{tag}_{run}@test.com"
    r = s.post(f"{API}/auth/register", json={"email": email, "password": "Test@1234", "name": f"TEST_{tag}"})
    r.raise_for_status()
    u = r.json()
    if tag == "uiinv":
        s.post(f"{API}/device/ping", json={"device_id": f"dev-{uuid.uuid4().hex}", "fp": uuid.uuid4().hex}).raise_for_status()
    if tag == "uiold":
        db.users.update_one({"user_id": u["user_id"]}, {"$set": {"created_at": (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()}})
    out[tag] = {"email": email, "user_id": u["user_id"], "display_id": u["display_id"]}
print(json.dumps(out))
