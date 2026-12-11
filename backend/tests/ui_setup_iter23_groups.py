# UI setup iter23 groups: creator A (10k coins) + invitee B (unique name)
import json, os, sys
sys.path.insert(0, "/app/backend/tests")
from conftest import new_user
from pymongo import MongoClient
from dotenv import load_dotenv
load_dotenv("/app/backend/.env")
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
a, b = new_user("ui23ga"), new_user("ui23gb")
db.users.update_one({"user_id": a.me["user_id"]}, {"$set": {"coins": 10000, "name": "TEST_GrpOwnerA"}})
db.users.update_one({"user_id": b.me["user_id"]}, {"$set": {"name": "TEST_InviteeB23"}})
print(json.dumps({"a": a.email, "a_id": a.me["user_id"], "b": b.email, "b_id": b.me["user_id"], "b_did": b.me.get("display_id")}))
