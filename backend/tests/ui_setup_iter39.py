# UI setup for iteration 39 (referral panel/backpack). Run: python ui_setup_iter39.py setup|cleanup
import json, os, sys, uuid, secrets
from datetime import datetime, timedelta, timezone
import requests
from pymongo import MongoClient

def _env(p, k):
    for l in open(p):
        if l.startswith(k + "="):
            return l.split("=", 1)[1].strip().strip('"')

API = _env("/app/frontend/.env", "REACT_APP_BACKEND_URL").rstrip("/") + "/api"
DB = MongoClient(_env("/app/backend/.env", "MONGO_URL"))[_env("/app/backend/.env", "DB_NAME")]
OUT = "/tmp/ui39.json"

def reg(tag, domain="test.com"):
    s = requests.Session()
    em = f"TEST_ui39_{tag}_{uuid.uuid4().hex[:5]}@{domain}".lower()
    r = s.post(f"{API}/auth/register", json={"email": em, "password": "Test@1234", "name": f"TEST_{tag}"})
    r.raise_for_status()
    return s, {**r.json(), "email": em}

def ping(s, d=None, fp=None):
    s.post(f"{API}/device/ping", json={"device_id": d or "dev-" + uuid.uuid4().hex, "fp": fp or uuid.uuid4().hex}).raise_for_status()

if sys.argv[1] == "setup":
    st = {"users": {}}
    old_iso = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    for tag in ("agent", "old", "new", "sd1", "sd2", "tmp", "nopanel"):
        s, u = reg(tag, "mailinator.com" if tag == "tmp" else "test.com")
        st["users"][tag] = u
        if tag in ("new", "tmp"):
            ping(s)
        if tag in ("sd1", "sd2"):
            ping(s, "dev-shared-ui39-" + st.setdefault("shared", uuid.uuid4().hex[:8]))
        if tag == "old":
            DB.users.update_one({"user_id": u["user_id"]}, {"$set": {"created_at": old_iso, "coins": 50000}})
    ag = st["users"]["agent"]["user_id"]
    item = DB.store_items.find_one({"type": "frame", "deleted": {"$ne": True}}, {"_id": 0, "item_id": 1})
    st["item"] = item["item_id"] if item else None
    DB.users.update_one({"user_id": ag}, {"$set": {"referral_access": True, **({"owned": [item["item_id"]]} if item else {})}})
    cid = "TEST_ui39_cover_" + uuid.uuid4().hex[:6]
    DB.covers.insert_one({"cover_id": cid, "user_id": ag, "title": "TEST UI song", "draft": False, "audio_url": "", "liked_by": [],
                          "comments_count": 0, "plays": 0, "created_at": datetime.now(timezone.utc).isoformat(), "song_id": "", "kind": "solo"})
    st["cover"] = cid
    so = requests.Session(); so.post(f"{API}/auth/login", json={"email": st["users"]["old"]["email"], "password": "Test@1234"})
    r = so.post(f"{API}/covers/{cid}/gift", json={"gift_id": "p_bouquet", "count": 3}); print("cover gift", r.status_code)
    tok = "TEST_" + secrets.token_urlsafe(24)
    dev = DB.users.find_one({"email": "aahankhan88998@gmail.com"}, {"_id": 0, "user_id": 1})
    DB.user_sessions.insert_one({"user_id": dev["user_id"], "session_token": tok, "expires_at": datetime.now(timezone.utc) + timedelta(hours=3),
                                 "created_at": datetime.now(timezone.utc).isoformat()})
    st["dev_token"] = tok
    st["ref_cfg_existed"] = DB.app_settings.find_one({"key": "referral"}, {"_id": 0})
    json.dump(st, open(OUT, "w"), indent=1)
    print(json.dumps({k: {"id": v["display_id"], "email": v["email"]} for k, v in st["users"].items()}, indent=1), st["item"], cid)
else:
    st = json.load(open(OUT))
    ids = [u["user_id"] for u in st["users"].values()]
    for c, q in (("users", {"user_id": {"$in": ids}}), ("devices", {"user_id": {"$in": ids}}), ("referrals", {"agent_id": {"$in": ids}}),
                 ("wallet_logs", {"user_id": {"$in": ids}}), ("notifications", {"user_id": {"$in": ids}}), ("dms", {"to_id": {"$in": ids}}),
                 ("gift_logs", {"to_id": {"$in": ids}}), ("cover_gifts", {"cover_id": st["cover"]}), ("covers", {"cover_id": st["cover"]}),
                 ("user_sessions", {"session_token": st["dev_token"]}), ("checkins", {"user_id": {"$in": ids}})):
        print(c, DB[c].delete_many(q).deleted_count)
    if st["ref_cfg_existed"] is None:
        DB.app_settings.delete_one({"key": "referral"})
