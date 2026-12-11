# UI setup for iteration 27: TEST family owner (battle room + cover), member, invitee. Use `cleanup` arg to delete.
import io, json, os, struct, sys, uuid, wave
import requests
from pymongo import MongoClient

API = os.environ["REACT_APP_BACKEND_URL"].rstrip("/") + "/api"
mongo = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
STATE = "/tmp/ui_iter27.json"

if len(sys.argv) > 1 and sys.argv[1] == "cleanup":
    st = json.load(open(STATE))
    ids = [u["uid"] for u in st["users"].values()]
    fams = [f["family_id"] for f in mongo.families.find({"owner_id": {"$in": ids}})]
    mongo.families.delete_many({"family_id": {"$in": fams}})
    mongo.family_checkins.delete_many({"family_id": {"$in": fams}})
    mongo.family_invites.delete_many({"$or": [{"family_id": {"$in": fams}}, {"to_id": {"$in": ids}}]})
    mongo.rooms.delete_many({"owner_id": {"$in": ids}})
    mongo.covers.delete_many({"user_id": {"$in": ids}})
    mongo.checkins.delete_many({"user_id": {"$in": ids}})
    mongo.users.delete_many({"user_id": {"$in": ids}})
    print("cleaned", ids, fams)
    sys.exit()

users = {}
for tag in ("own", "mem", "inv"):
    s = requests.Session()
    email = f"test_ui27_{tag}_{uuid.uuid4().hex[:5]}@test.com"
    s.post(f"{API}/auth/register", json={"email": email, "password": "Test@1234", "name": f"TEST_ui27_{tag}"}).raise_for_status()
    me = s.get(f"{API}/auth/me").json()
    users[tag] = {"email": email, "uid": me["user_id"], "did": me["display_id"], "s": s}
o, m = users["own"]["s"], users["mem"]["s"]
fid = o.post(f"{API}/families", json={"name": "TEST_UIFam27", "slogan": "orig"}).json()["family_id"]
o.post(f"{API}/families/{fid}/invite", json={"user_ids": [users["mem"]["uid"]]})
iid = m.get(f"{API}/family-invites").json()[0]["id"]
m.post(f"{API}/family-invites/{iid}/accept").raise_for_status()
room = m.post(f"{API}/rooms", json={"name": "TEST_BattleUI27", "mode": "battle"}).json()["room_id"]
b = io.BytesIO(); w = wave.open(b, "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
w.writeframes(b"".join(struct.pack("<h", int(8000 * ((i // 20) % 2 - 0.5))) for i in range(16000))); w.close()
cov = m.post(f"{API}/covers", data={"title": "TEST_UICover27", "duration": "2"}, files={"audio": ("c.wav", b.getvalue(), "audio/wav")}).json()["cover_id"]
m.post(f"{API}/families/{fid}/checkin")
o.post(f"{API}/families/{fid}/checkin")
# make inviter follow the invitee so the invite sheet lists them without search too
for u in users.values():
    u.pop("s")
json.dump({"users": users, "fid": fid, "room": room, "cover": cov}, open(STATE, "w"))
print(json.dumps({"users": users, "fid": fid, "room": room, "cover": cov}))
