# Make the iter27 UI users own+mem a couple, and mem hides the CP (pair-level hide UI check)
import json, os, requests
API = os.environ["REACT_APP_BACKEND_URL"].rstrip("/") + "/api"
st = json.load(open("/tmp/ui_iter27.json"))
def s(tag):
    x = requests.Session(); x.post(f"{API}/auth/login", json={"email": st["users"][tag]["email"], "password": "Test@1234"}).raise_for_status(); return x
a, b = s("own"), s("mem")
r = a.post(f"{API}/cp/request/{st['users']['mem']['uid']}"); print(r.status_code, r.text[:100])
print(b.post(f"{API}/cp/{r.json()['id']}/accept").status_code)
print(b.post(f"{API}/cp/hide", json={"hidden": True}).json().get("hidden"))
