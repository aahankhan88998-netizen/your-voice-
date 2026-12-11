# UI setup iter13: CP pair (A owns room, seat 1; B invited to seat 2), cp_points 12000 (Lv.2), A tagged official_admin
# usage: python ui_setup_iter13.py setup | move <rid> <a_email> <b_email> <a_idx> <b_idx>
import json
import os
import sys
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room, login, OWNER
from pymongo import MongoClient
from dotenv import load_dotenv

load_dotenv("/app/backend/.env")
db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]


def seat(a, b, rid, ai, bi):
    a.post(f"{API}/rooms/{rid}/enter", json={})
    b.post(f"{API}/rooms/{rid}/enter", json={})
    b.post(f"{API}/rooms/{rid}/seat/leave")
    a.post(f"{API}/rooms/{rid}/seat/leave")
    r = a.post(f"{API}/rooms/{rid}/seat/take", json={"index": ai})
    assert r.status_code == 200, r.text
    r = a.post(f"{API}/rooms/{rid}/invite", json={"user_id": b.me["user_id"], "index": bi})
    assert r.status_code == 200, r.text
    r = b.post(f"{API}/rooms/{rid}/invite/accept")
    assert r.status_code == 200, r.text


if sys.argv[1] == "setup":
    a, b = new_user("ui13cpa"), new_user("ui13cpb")
    a.post(f"{API}/cp/request/{b.me['user_id']}")
    inc = b.get(f"{API}/cp/me").json()["incoming"]
    b.post(f"{API}/cp/{inc[0]['id']}/accept")
    db.users.update_many({"user_id": {"$in": [a.me["user_id"], b.me["user_id"]]}}, {"$set": {"cp_points": 12000}})
    owner = login(**OWNER)
    owner.post(f"{API}/admin/users/{a.me['user_id']}/tag", json={"tag": "official_admin", "value": True})
    rid = new_room(a, name="TEST_ui13_cp")
    seat(a, b, rid, 1, 2)
    print(json.dumps({"a_email": a.email, "b_email": b.email, "a_uid": a.me["user_id"], "b_uid": b.me["user_id"], "rid": rid}))
else:
    _, _, rid, ae, be, ai, bi = sys.argv
    a, b = login(ae, "Test@1234"), login(be, "Test@1234")
    seat(a, b, rid, int(ai), int(bi))
    st = a.get(f"{API}/rooms/{rid}/state").json()
    print([(s["index"], s["user_id"]) for s in st["seats"] if s["user_id"]])
