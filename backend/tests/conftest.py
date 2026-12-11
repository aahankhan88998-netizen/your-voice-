import os
import json
import uuid
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL")
if not BASE_URL:
    with open("/app/frontend/.env") as f:
        for line in f:
            if line.startswith("REACT_APP_BACKEND_URL="):
                BASE_URL = line.split("=", 1)[1].strip()
BASE_URL = BASE_URL.rstrip("/")
API = f"{BASE_URL}/api"
OWNER = {"email": "owner@ktvroom.com", "password": "Owner@123"}
TRACK = "/tmp/ktv_test_created.jsonl"


def track(kind, ident):
    with open(TRACK, "a") as f:
        f.write(json.dumps({"kind": kind, "id": ident}) + "\n")


def login(email, password):
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    s.me = r.json()
    return s


def new_user(prefix="u"):
    s = requests.Session()
    email = f"test_{prefix}_{uuid.uuid4().hex[:8]}@example.com"
    r = s.post(f"{API}/auth/register", json={"email": email, "password": "Test@1234", "name": f"TEST_{prefix}"})
    assert r.status_code == 200, r.text
    s.me = r.json()
    s.email = email
    track("user", s.me["user_id"])
    return s


def new_room(sess, mode="chat", name=None):
    r = sess.post(f"{API}/rooms", json={"name": name or f"TEST_{mode}_room", "mode": mode})
    assert r.status_code == 200, r.text
    rid = r.json()["room_id"]
    track("room", rid)
    return rid


@pytest.fixture(scope="session")
def owner():
    return login(**OWNER)
