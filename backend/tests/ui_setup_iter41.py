# UI setup/cleanup for iteration 41 (owner referral/history). Usage: python ui_setup_iter41.py setup|cleanup
import sys, json, uuid, requests
from datetime import datetime, timezone
from pymongo import MongoClient


def _env(p, k):
    for l in open(p):
        if l.startswith(k + "="):
            return l.split("=", 1)[1].strip().strip('"')


API = _env("/app/frontend/.env", "REACT_APP_BACKEND_URL").rstrip("/") + "/api"
DB = MongoClient(_env("/app/backend/.env", "MONGO_URL"))[_env("/app/backend/.env", "DB_NAME")]
F = "/tmp/iter41_ui.json"

if sys.argv[1] == "setup":
    run = uuid.uuid4().hex[:6]
    out = {"users": {}, "orders": []}
    for t in ("agent", "admin"):
        e = f"test_ui41{t}_{run}@test.com"
        u = requests.post(f"{API}/auth/register", json={"email": e, "password": "Test@1234", "name": f"TEST_UI41{t}"}).json()
        out["users"][t] = {"email": e, "user_id": u["user_id"], "display_id": u["display_id"]}
    DB.users.update_one({"user_id": out["users"]["admin"]["user_id"]}, {"$set": {"role": "admin"}})
    for kind, extra in (("vip", {"level": 3, "inr": 499}), ("coins", {"coins": 100000, "inr": 99})):
        oid = f"TEST_ui41_{kind}_{run}"
        DB.payments.insert_one({"order_id": oid, "user_id": out["users"]["agent"]["user_id"], "kind": kind, "status": "paid", "method": "upi",
                                "created_at": datetime.now(timezone.utc).isoformat(), **extra})
        out["orders"].append(oid)
    json.dump(out, open(F, "w"))
    print(json.dumps(out))
else:
    d = json.load(open(F))
    ids = [u["user_id"] for u in d["users"].values()]
    for c in ("notifications", "wallet_logs", "devices"):
        DB[c].delete_many({"user_id": {"$in": ids}})
    DB.dms.delete_many({"$or": [{"to_id": {"$in": ids}}, {"from_id": {"$in": ids}}]})
    DB.users.delete_many({"user_id": {"$in": ids}})
    DB.payments.delete_many({"order_id": {"$in": d["orders"]}})
    print("cleaned")
