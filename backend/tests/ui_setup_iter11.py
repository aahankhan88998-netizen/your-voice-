# UI setup iter11: test user with diamonds + best_singer tag, seated in owner TEST_ room
import json
import sys
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room, login, OWNER

owner = login(**OWNER)
u = new_user("ui11")
rid = new_room(owner, name="TEST_ui11_room")
owner.post(f"{API}/rooms/{rid}/enter", json={})
u.post(f"{API}/rooms/{rid}/enter", json={})
owner.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0})
r = u.post(f"{API}/rooms/{rid}/seat/take", json={"index": 2})
print("take", r.text)
st = owner.get(f"{API}/rooms/{rid}").json()
reqs = st.get("requests") or st.get("seat_requests") or []
for q in reqs:
    print("accept", owner.post(f"{API}/rooms/{rid}/requests/{q['id']}/accept").text)
owner.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": u.me["user_id"], "gift_id": "fx_yacht", "count": 3})  # 14997 diamonds
owner.post(f"{API}/admin/users/{u.me['user_id']}/tag", json={"tag": "best_singer", "value": True})
seats = owner.get(f"{API}/rooms/{rid}").json().get("seats") or owner.get(f"{API}/rooms/{rid}").json().get("room", {}).get("seats")
print(json.dumps({"email": u.email, "uid": u.me["user_id"], "display_id": u.me.get("display_id"), "rid": rid,
                  "seats": [s.get("user_id") for s in (seats or [])]}))
