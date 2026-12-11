# Race check: concurrent referral sends of the same new ID should reward only once
import json, uuid, concurrent.futures as cf
import requests
from pymongo import MongoClient
st = json.load(open("/tmp/ui39.json"))
API = open("/app/frontend/.env").read().split("REACT_APP_BACKEND_URL=")[1].split()[0].rstrip("/") + "/api"
DB = MongoClient("mongodb://localhost:27017")["test_database"]
s = requests.Session()
em = f"test_ui39_race_{uuid.uuid4().hex[:5]}@test.com"
u = s.post(f"{API}/auth/register", json={"email": em, "password": "Test@1234", "name": "TEST_race"}).json()
s.post(f"{API}/device/ping", json={"device_id": "dev-" + uuid.uuid4().hex, "fp": uuid.uuid4().hex})
st["users"]["race"] = {**u, "email": em}
json.dump(st, open("/tmp/ui39.json", "w"))
a = requests.Session(); a.post(f"{API}/auth/login", json={"email": st["users"]["agent"]["email"], "password": "Test@1234"})
c0 = DB.users.find_one({"user_id": u["user_id"]})["coins"]
pair = {"pairs": [{"old_id": st["users"]["old"]["display_id"], "new_id": u["display_id"]}]}
with cf.ThreadPoolExecutor(6) as ex:
    res = list(ex.map(lambda _: a.post(f"{API}/referral/send", json=pair).json()["results"][0]["status"], range(6)))
print(res, "coins delta", DB.users.find_one({"user_id": u["user_id"]})["coins"] - c0)
