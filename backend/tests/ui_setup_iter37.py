# Iter37 UI setup/cleanup: TEST_ host with room, admin/block/mute users, 3 gifters, TEST_ lucky gift (price 1, 0% return)
import os, sys, json, uuid, requests
from pymongo import MongoClient
sys.path.insert(0, "/app/backend")
from seed_data import GIFTS

API = os.environ["REACT_APP_BACKEND_URL"].rstrip("/") + "/api"
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
STATE = "/tmp/iter37_state.json"


def reg(tag):
    s = requests.Session()
    email = f"test_i37ui_{tag}_{uuid.uuid4().hex[:5]}@test.com"
    r = s.post(f"{API}/auth/register", json={"email": email, "password": "Test@1234", "name": f"TEST_i37{tag}"})
    r.raise_for_status()
    s.me = r.json()
    s.email = email
    return s


if sys.argv[1] == "create":
    host = reg("host")
    rid = host.post(f"{API}/rooms", json={"name": "TEST_i37_ui_room", "mode": "chat"}).json()["room_id"]
    host.post(f"{API}/rooms/{rid}/enter", json={})
    users = {}
    for tag, act in (("adm", "admin"), ("blk", "block"), ("mut", "mute")):
        u = reg(tag)
        u.post(f"{API}/rooms/{rid}/enter", json={})
        print(act, host.post(f"{API}/rooms/{rid}/users/{u.me['user_id']}/{act}").status_code)
        users[tag] = {"user_id": u.me["user_id"], "display_id": u.me.get("display_id")}
    gift = min((g for g in GIFTS), key=lambda g: g["price"])
    for i, amt in enumerate((30, 20, 10)):
        g = reg(f"gf{i}")
        g.post(f"{API}/rooms/{rid}/enter", json={})
        print("gift", g.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": host.me["user_id"], "gift_id": gift["id"], "count": amt}).status_code)
        users[f"gf{i}"] = {"user_id": g.me["user_id"]}
    lid = "lucky_test_i37"
    db.lucky_gifts.insert_one({"gift_id": lid, "name": "TEST_LuckyI37", "price": 1, "return_pct": 0, "image": "", "created_at": "x"})
    st = {"host_email": host.email, "host_id": host.me["user_id"], "room_id": rid, "users": users, "lucky": lid}
    json.dump(st, open(STATE, "w"))
    print(json.dumps(st))
else:
    st = json.load(open(STATE))
    ids = [u["user_id"] for u in db.users.find({"email": {"$regex": r"^test_i37ui_"}}, {"_id": 0, "user_id": 1})]
    print("lucky", db.lucky_gifts.delete_one({"gift_id": st["lucky"], "name": "TEST_LuckyI37"}).deleted_count)
    print("room", db.rooms.delete_one({"room_id": st["room_id"], "name": "TEST_i37_ui_room"}).deleted_count)
    db.room_messages.delete_many({"room_id": st["room_id"]})
    db.room_presence.delete_many({"room_id": st["room_id"]})
    db.seat_requests.delete_many({"room_id": st["room_id"]})
    if ids:
        db.gift_logs.delete_many({"$or": [{"from_id": {"$in": ids}}, {"to_id": {"$in": ids}}]})
        db.wallet_logs.delete_many({"user_id": {"$in": ids}})
        db.coin_logs.delete_many({"user_id": {"$in": ids}})
        db.notifications.delete_many({"user_id": {"$in": ids}})
        db.user_sessions.delete_many({"user_id": {"$in": ids}})
        print("users", db.users.delete_many({"user_id": {"$in": ids}}).deleted_count)
