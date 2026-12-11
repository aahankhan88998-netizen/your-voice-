# UI setup for iteration 26: create a TEST couple (A,B) with cp_bubble on A; prints ids/emails
import os, uuid, json, requests
from pymongo import MongoClient
BASE = os.environ["REACT_APP_BACKEND_URL"].rstrip("/") + "/api"
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
out = {}
ss = []
for k in ("A", "B"):
    s = requests.Session(); e = f"test_ui26_{k.lower()}_{uuid.uuid4().hex[:6]}@test.com"
    assert s.post(f"{BASE}/auth/register", json={"email": e, "password": "Test@1234", "name": f"TEST_ui26_{k}"}).status_code in (200, 201)
    out[k] = {"email": e, "uid": s.get(f"{BASE}/auth/me").json()["user_id"]}; ss.append(s)
r = ss[0].post(f"{BASE}/cp/request/{out['B']['uid']}").json()
ss[1].post(f"{BASE}/cp/{r['id']}/accept")
db.users.update_one({"user_id": out["A"]["uid"]}, {"$set": {"coins": 1000000}})
ss[0].post(f"{BASE}/cp/store/cp_bubble/buy")
ss[0].post(f"{BASE}/dm/{out['B']['uid']}", json={"text": "TEST_cp bubble hello"})
json.dump(out, open("/tmp/ui26.json", "w"))
print(json.dumps(out))
