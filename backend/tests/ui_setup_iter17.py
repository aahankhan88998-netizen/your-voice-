# UI setup iter17 (color game full page): user A + TEST room. usage: python ui_setup_iter17.py
import json
import sys
sys.path.insert(0, "/app/backend/tests")
from conftest import new_user, new_room

a = new_user("ui17a")
rid = new_room(a, name="TEST_ui17_game")
print(json.dumps({"a_email": a.email, "rid": rid}))
