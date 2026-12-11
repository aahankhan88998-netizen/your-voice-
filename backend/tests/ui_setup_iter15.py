# UI setup iter15: test user A owns a TEST room (viewer in browser); owner enters and sends fx scene gifts to A
# usage: python ui_setup_iter15.py setup | send <rid> <to_uid> <gift_id> [<gift_id> ...] | leave <rid>
import json
import sys
import time
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room, login, OWNER

if sys.argv[1] == "setup":
    a = new_user("ui15a")
    rid = new_room(a, name="TEST_ui15_scenes")
    a.post(f"{API}/rooms/{rid}/enter", json={})
    print(json.dumps({"a_email": a.email, "a_uid": a.me["user_id"], "rid": rid}))
elif sys.argv[1] == "send":
    rid, to = sys.argv[2], sys.argv[3]
    o = login(**OWNER)
    o.post(f"{API}/rooms/{rid}/enter", json={})
    for gid in sys.argv[4:]:
        r = o.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": to, "gift_id": gid, "count": 1})
        print(gid, r.status_code, r.text[:120])
        time.sleep(0.3)
elif sys.argv[1] == "leave":
    o = login(**OWNER)
    print(o.post(f"{API}/rooms/{sys.argv[2]}/leave").status_code)
