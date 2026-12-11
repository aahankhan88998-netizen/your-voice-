# UI setup for iter10 CP: TEST_ users A,B,C, chat room by A -> /tmp/ui10.json
import json
import sys
sys.path.insert(0, "/app/backend/tests")
from conftest import new_user, new_room

a, b, c = new_user("ui10A"), new_user("ui10B"), new_user("ui10C")
room = new_room(a, "chat", "TEST_ui10_room")
d = {"pw": "Test@1234", "room": room}
for k, s in (("a", a), ("b", b), ("c", c)):
    d[k] = s.email
    d[k + "_id"] = s.me["user_id"]
    d[k + "_did"] = s.me["display_id"]
    d[k + "_tok"] = s.cookies.get("access_token")
json.dump(d, open("/tmp/ui10.json", "w"))
print(json.dumps(d))
