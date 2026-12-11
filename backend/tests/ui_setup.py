# Setup data for UI tests (TEST_ users, room, entry store item) -> /tmp/ui_ctx.json
import json
import sys
sys.path.insert(0, "/app/backend/tests")
from conftest import API, new_user, new_room, login, OWNER, track
from test_phase3_features import png_bytes

a, b = new_user("uiA"), new_user("uiB")
rid = new_room(a, "chat", "TEST_ui_chat")
owner = login(**OWNER)
r = owner.post(f"{API}/admin/store", data={"type": "entry", "name": "TEST_ui_entry", "price": "5"},
               files={"image": ("e.png", png_bytes(), "image/png")})
item = r.json()
track("store", item["item_id"])
b.post(f"{API}/store/{item['item_id']}/buy")
b.post(f"{API}/store/{item['item_id']}/equip")
json.dump({"a": a.email, "b": b.email, "pw": "Test@1234", "a_id": a.me["user_id"], "b_id": b.me["user_id"],
           "a_did": a.me.get("display_id"), "b_did": b.me.get("display_id"), "rid": rid, "item": item["item_id"]},
          open("/tmp/ui_ctx.json", "w"))
print(open("/tmp/ui_ctx.json").read())
