# UI setup iter24: owner A + member B in a group, A posts 2 msgs + a red packet (B gets unread), A sends B a DM
import json, os, sys
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user
from pymongo import MongoClient
from dotenv import load_dotenv
load_dotenv("/app/backend/.env")
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
a, b = new_user("ui24ga"), new_user("ui24gb")
db.users.update_one({"user_id": a.me["user_id"]}, {"$set": {"coins": 10000, "name": "TEST_Grp24A"}})
g = a.post(f"{API}/groups", json={"name": "TEST_UI24 Group", "category": "Games"}).json()
b.post(f"{API}/groups/{g['group_id']}/join")
b.get(f"{API}/groups/{g['group_id']}/messages")
a.post(f"{API}/groups/{g['group_id']}/messages", json={"text": "hello B"})
a.post(f"{API}/groups/{g['group_id']}/red", json={"total": 100, "qty": 2, "mode": "lucky", "wish": "TEST wish"})
a.post(f"{API}/dm/{b.me['user_id']}", json={"text": "TEST dm hi"})
print(json.dumps({"a": a.email, "b": b.email, "a_id": a.me["user_id"], "b_id": b.me["user_id"], "gid": g["group_id"], "did": g["display_id"]}))
