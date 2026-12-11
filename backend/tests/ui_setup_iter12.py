# UI setup iter12: UI user + host user with two TEST_ rooms (for minimize / room switch tests)
import json
import sys
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room

ui = new_user("ui12")
host = new_user("ui12host")
r1 = new_room(host, name="TEST_ui12_roomA")
r2 = new_room(host, name="TEST_ui12_roomB")
host.post(f"{API}/rooms/{r1}/enter", json={})
print(json.dumps({"ui_email": ui.email, "ui_uid": ui.me["user_id"], "host_email": host.email, "host_uid": host.me["user_id"], "r1": r1, "r2": r2}))
