# Iter38 UI setup/cleanup: TEST_ singer with a cover (song sample_safar) so owner can view/follow/gift it
import os, sys, json, uuid, requests
sys.path.insert(0, "/app/backend/tests")
from test_cover_player_game_iter38 import API, mdb, wav_bytes

STATE = "/tmp/iter38_state.json"
if sys.argv[1] == "create":
    s = requests.Session()
    email = f"test_i38ui_{uuid.uuid4().hex[:5]}@test.com"
    me = s.post(f"{API}/auth/register", json={"email": email, "password": "Test@1234", "name": "TEST_i38Singer"}).json()
    c = s.post(f"{API}/covers", data={"title": "TEST_i38 UI Cover", "song_id": "sample_safar", "duration": "30"},
               files={"audio": ("t.wav", wav_bytes(30), "audio/wav")}).json()
    st = {"email": email, "user_id": me["user_id"], "cover_id": c["cover_id"]}
    json.dump(st, open(STATE, "w"))
    print(json.dumps(st))
elif sys.argv[1] == "bet":
    st = json.load(open(STATE))
    s = requests.Session()
    s.post(f"{API}/auth/login", json={"email": st["email"], "password": "Test@1234"})
    print(s.post(f"{API}/game/bet", json={"cards": sys.argv[2].split(","), "amount": int(sys.argv[3])}).text)
else:
    st = json.load(open(STATE))
    print("cover", mdb.covers.update_one({"cover_id": st["cover_id"], "user_id": st["user_id"]}, {"$set": {"deleted": True}}).modified_count)
    owner = mdb.users.find_one({"email": "owner@ktvroom.com"})
    print("unfollow", mdb.follows.delete_many({"follower_id": owner["user_id"], "following_id": st["user_id"]}).deleted_count)
