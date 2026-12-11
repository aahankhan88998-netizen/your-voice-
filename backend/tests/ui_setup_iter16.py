# UI setup iter16 (color game): user A + TEST room + 4 helper users (for forcing A's win). usage: python ui_setup_iter16.py setup
import json
import sys
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room

if sys.argv[1] == "setup":
    a = new_user("ui16a")
    rid = new_room(a, name="TEST_ui16_game")
    helpers = [new_user(f"ui16h{i}").email for i in range(4)]
    print(json.dumps({"a_email": a.email, "a_uid": a.me["user_id"], "rid": rid, "helpers": helpers}))
