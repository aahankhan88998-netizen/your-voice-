# Seat A (owner) on seat 0 and B on seat 3 in A's room, then keep B (and A) presence alive for N seconds
import json
import sys
import time
import requests
sys.path.insert(0, "/app/backend/tests")
from conftest import API

d = json.load(open("/tmp/ui10.json"))
A = {"Authorization": f"Bearer {d['a_tok']}"}
B = {"Authorization": f"Bearer {d['b_tok']}"}
rid = d["room"]
print(requests.post(f"{API}/rooms/{rid}/enter", json={}, headers=A).status_code)
print(requests.post(f"{API}/rooms/{rid}/enter", json={}, headers=B).status_code)
print(requests.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0}, headers=A).text)
print(requests.post(f"{API}/rooms/{rid}/seat/take", json={"index": 3}, headers=B).text)
st = requests.get(f"{API}/rooms/{rid}/state", headers=A).json()
rq = st["requests"][0]["id"] if st["requests"] else None
print(requests.post(f"{API}/rooms/{rid}/requests/{rq}/approve", headers=A).text if rq else "no req")
end = time.time() + int(sys.argv[1] if len(sys.argv) > 1 else 150)
while time.time() < end:
    s = requests.get(f"{API}/rooms/{rid}/state", headers=B).json()
    requests.get(f"{API}/rooms/{rid}/state", headers=A)
    print([(x["index"], x["user_id"], (x.get("user") or {}).get("cp_partner_id")) for x in s["seats"] if x["user_id"]], flush=True)
    time.sleep(8)
