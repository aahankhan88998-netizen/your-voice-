# iter31 setup: temp developer session + wealth levels (1/10/15/20) + 4 TEST users with exp; `cleanup` arg restores
import json, sys, uuid, secrets, datetime, requests
from pymongo import MongoClient
from tests.conftest import API, new_user

db = MongoClient("mongodb://localhost:27017")["test_database"]
STATE = "/tmp/iter31_wealth.json"
DEV_UID = "user_af4e338e9f8c"

if len(sys.argv) > 1 and sys.argv[1] == "cleanup":
    st = json.load(open(STATE))
    h = {"Authorization": f"Bearer {st['tok']}"}
    cur = requests.get(f"{API}/dev/settings", headers=h).json()
    cur["wealth_levels"] = st["orig_wealth"]
    cur["charm_levels"] = st["orig_charm"]
    body = {k: cur[k] for k in ("welcome_coins", "welcome_message", "welcome_frame", "welcome_entry", "vip_levels", "wealth_levels", "charm_levels") if k in cur}
    print("restore", requests.put(f"{API}/dev/settings", headers=h, json=body).status_code)
    db.user_sessions.delete_one({"session_token": st["tok"]})
    for uid in st["users"]:
        db.users.delete_one({"user_id": uid, "email": {"$regex": "^test_"}})
    print("cleaned")
    sys.exit()

tok = "test31_" + secrets.token_urlsafe(20)
db.user_sessions.insert_one({"user_id": DEV_UID, "session_token": tok, "expires_at": datetime.datetime.utcnow() + datetime.timedelta(hours=3),
                             "created_at": datetime.datetime.utcnow().isoformat()})
h = {"Authorization": f"Bearer {tok}"}
cur = requests.get(f"{API}/dev/settings", headers=h)
print("dev settings", cur.status_code)
cur = cur.json()
orig_w, orig_c = cur.get("wealth_levels", []), cur.get("charm_levels", [])
body = {k: cur[k] for k in ("welcome_coins", "welcome_message", "welcome_frame", "welcome_entry", "vip_levels", "charm_levels") if k in cur}
body["wealth_levels"] = [{"level": lv, "required": req, "reward": 0} for lv, req in ((1, 1000001), (10, 2000001), (15, 3000001), (20, 4000001))]
r = requests.put(f"{API}/dev/settings", headers=h, json=body)
print("put", r.status_code, r.text[:200])
users = []
out = {}
for lv, exp in ((1, 1000001), (10, 2000001), (15, 3000001), (20, 4000001)):
    s = new_user(f"w{lv}")
    db.users.update_one({"user_id": s.me["user_id"]}, {"$set": {"exp": exp}})
    me = s.get(f"{API}/auth/me").json()
    print(lv, me.get("wealth_level"), me.get("wealth_badge"), s.email)
    users.append(s.me["user_id"]); out[lv] = s.email
json.dump({"tok": tok, "orig_wealth": orig_w, "orig_charm": orig_c, "users": users, "emails": out}, open(STATE, "w"))
