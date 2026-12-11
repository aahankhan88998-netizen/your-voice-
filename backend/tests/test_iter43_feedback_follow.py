# Iteration 43: feedback -> owner notification, follow/connections lists
import os, time, uuid
import pytest, requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
OWNER = {"email": "owner@ktvroom.com", "password": "Owner@123"}


def login(email, password):
    s = requests.Session()
    r = s.post(f"{BASE_URL}/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return s, s.get(f"{BASE_URL}/api/auth/me").json()


def register():
    email = f"t43_{uuid.uuid4().hex[:6]}@x.com"
    s = requests.Session()
    r = s.post(f"{BASE_URL}/api/auth/register", json={"email": email, "password": "Test@1234", "name": "TEST_i43"})
    assert r.status_code in (200, 201), r.text
    return s, s.get(f"{BASE_URL}/api/auth/me").json()


@pytest.fixture(scope="module")
def users():
    return register(), register()


# Feedback notifies owner
def test_feedback_notifies_owner(users):
    (s1, u1), _ = users
    txt = f"TEST_feedback_{uuid.uuid4().hex[:6]}"
    r = s1.post(f"{BASE_URL}/api/feedback", json={"kind": "bug", "text": txt})
    assert r.status_code == 200 and r.json()["ok"] is True
    so, _ = login(**OWNER)
    notes = so.get(f"{BASE_URL}/api/notifications", params={"types": "feedback"}).json()
    items = notes if isinstance(notes, list) else notes.get("items", notes.get("notifications", []))
    match = [n for n in items if txt in n.get("text", "")]
    assert match, f"no feedback notif: {str(notes)[:300]}"
    n = match[0]
    assert n["type"] == "feedback"
    assert str(u1["display_id"]) in n["text"]
    assert "(bug)" in n["text"]
    assert n["from"]["user_id"] == u1["user_id"]


def test_feedback_empty_rejected(users):
    (s1, _), _ = users
    r = s1.post(f"{BASE_URL}/api/feedback", json={"kind": "bug", "text": "   "})
    assert r.status_code == 400


def test_feedback_unauth():
    r = requests.post(f"{BASE_URL}/api/feedback", json={"kind": "bug", "text": "x"})
    assert r.status_code == 401


# Follow + connections lists
def test_follow_and_connections(users):
    (s1, u1), (s2, u2) = users
    assert s1.post(f"{BASE_URL}/api/users/{u2['user_id']}/follow").json()["is_following"] is True
    assert s2.post(f"{BASE_URL}/api/users/{u1['user_id']}/follow").json()["is_following"] is True
    fol = s1.get(f"{BASE_URL}/api/users/{u1['user_id']}/connections", params={"kind": "following"}).json()
    fs = s1.get(f"{BASE_URL}/api/users/{u1['user_id']}/connections", params={"kind": "followers"}).json()
    assert any(x["user_id"] == u2["user_id"] for x in fol)
    assert any(x["user_id"] == u2["user_id"] for x in fs)
    prof = s1.get(f"{BASE_URL}/api/users/{u1['user_id']}").json()
    assert prof["following"] == 1 and prof["followers"] == 1
