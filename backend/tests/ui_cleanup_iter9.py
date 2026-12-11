# Restore dev settings from /tmp/settings_backup_iter9.json, delete iter9 UI payments (by test user ids) and the dev session
import copy
import json
import os
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from conftest import API

load_dotenv("/app/backend/.env")
DB = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
cfg = json.load(open("/tmp/ui9.json"))
orig = json.load(open("/tmp/settings_backup_iter9.json"))
s = requests.Session()
s.headers["Authorization"] = f"Bearer {cfg['dev_tok']}"
p = {k: copy.deepcopy(orig.get(k)) for k in ("welcome_coins", "welcome_message", "welcome_frame", "welcome_entry", "vip_levels", "wealth_levels", "charm_levels", "recharge_packs", "reaction_price")}
p["upi_id"], p["upi_name"] = orig.get("upi_id") or "", orig.get("upi_name") or ""
print("restore", s.put(f"{API}/dev/settings", json=p).status_code)
if not orig.get("upi_id"):
    DB.app_settings.update_one({"key": "global"}, {"$unset": {"upi_id": "", "upi_name": ""}})
print("payments", DB.payments.delete_many({"user_id": {"$in": [cfg["a_id"], cfg["b_id"]]}}).deleted_count)
DB.user_sessions.delete_one({"session_token": cfg["dev_tok"]})
now = DB.app_settings.find_one({"key": "global"}, {"_id": 0})
print("settings identical to backup:", now == orig)
