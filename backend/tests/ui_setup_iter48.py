# UI setup for iteration 48: creates TEST_ users A (VIP2+VIP5, family owner, room owner) and B (family member, visitor of A)
import os, sys, json, uuid, requests
from pymongo import MongoClient
from dotenv import load_dotenv
load_dotenv("/app/frontend/.env"); load_dotenv("/app/backend/.env")
API = os.environ["REACT_APP_BACKEND_URL"].rstrip("/") + "/api"
mdb = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
STATE = "/tmp/it48_ui.json"

if len(sys.argv) > 1 and sys.argv[1] == "cleanup":
    st = json.load(open(STATE))
    mdb.families.delete_one({"family_id": st["fid"]})
    mdb.rooms.delete_one({"room_id": st["rid"]}); mdb.room_presence.delete_many({"room_id": st["rid"]}); mdb.messages.delete_many({"room_id": st["rid"]})
    for iid in st.get("items", []):
        mdb.store_items.delete_one({"item_id": iid})
    for u in st["users"]:
        mdb.users.delete_one({"user_id": u}); mdb.profile_visits.delete_many({"$or": [{"user_id": u}, {"visitor_id": u}]})
        mdb.game_bets.delete_many({"user_id": u}); mdb.notifications.delete_many({"user_id": u})
    print("cleaned"); sys.exit()

def reg(tag):
    s = requests.Session(); em = f"test_it48ui_{tag}_{uuid.uuid4().hex[:6]}@test.com"
    u = s.post(f"{API}/auth/register", json={"email": em, "password": "Test@1234", "name": f"TEST_UI{tag}"}).json()
    return s, u, em

owner = requests.Session(); owner.post(f"{API}/auth/login", json={"email": "owner@ktvroom.com", "password": "Owner@123"})
sa, a, ea = reg("A"); sb, b, eb = reg("B")
for lv in (2, 5):
    owner.post(f"{API}/admin/users/{a['user_id']}/vip-level", json={"level": lv, "days": 30})
sb.get(f"{API}/users/{a['user_id']}")
fid = sa.post(f"{API}/families", json={"name": f"TEST_Fam{uuid.uuid4().hex[:4]}"}).json()["family_id"]
sb.post(f"{API}/families/{fid}/join"); sa.post(f"{API}/families/{fid}/requests/{b['user_id']}/approve")
rid = sa.post(f"{API}/rooms", json={"name": "TEST_it48 UI room", "mode": "chat"}).json()["room_id"]
mdb.users.update_one({"user_id": a["user_id"]}, {"$set": {"coins": 1_000_000}})
st = {"a": a, "b": b, "ea": ea, "eb": eb, "fid": fid, "rid": rid, "users": [a["user_id"], b["user_id"]], "items": []}
json.dump(st, open(STATE, "w")); print(json.dumps({"ea": ea, "eb": eb, "a_id": a["user_id"], "a_disp": a.get("display_id"), "b_disp": b.get("display_id"), "rid": rid}))
