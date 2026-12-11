# Iter38: cover gift edge cases - lucky gift rejection (temp lucky gift inserted & removed), self-gift behaviour
import uuid
import requests
from test_cover_player_game_iter38 import API, mdb, register, wav_bytes


def test_lucky_and_self_gift():
    a, ua = register("LG")
    r = a.post(f"{API}/covers", data={"title": "TEST_lucky", "duration": "4"}, files={"audio": ("t.wav", wav_bytes(1), "audio/wav")})
    cid = r.json()["cover_id"]
    gid = f"TEST_lucky_{uuid.uuid4().hex[:6]}"
    sample = mdb.lucky_gifts.find_one({}, {"_id": 0}) or {}
    mdb.lucky_gifts.insert_one({**sample, "gift_id": gid, "name": "TEST_lucky", "price": 10, "return_pct": 50, "deleted": False})
    try:
        rl = a.post(f"{API}/covers/{cid}/gift", json={"gift_id": gid, "count": 1})
        print("lucky:", rl.status_code, rl.text[:100])
        assert rl.status_code == 400
        u0 = mdb.users.find_one({"user_id": ua["user_id"]})
        rs = a.post(f"{API}/covers/{cid}/gift", json={"gift_id": "p_bouquet", "count": 1})
        u1 = mdb.users.find_one({"user_id": ua["user_id"]})
        print("self gift:", rs.status_code, "coins", u0.get("coins"), "->", u1.get("coins"), "diamonds", u0.get("diamonds"), "->", u1.get("diamonds"))
    finally:
        mdb.lucky_gifts.delete_one({"gift_id": gid})
        a.delete(f"{API}/covers/{cid}")
