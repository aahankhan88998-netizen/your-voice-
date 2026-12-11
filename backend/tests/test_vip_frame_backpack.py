# VIP frame auto-equip + Backpack VIP tab tests (iteration 45)
import os
import uuid
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
OWNER = {"email": "owner@ktvroom.com", "password": "Owner@123"}


def login(email, password):
    s = requests.Session()
    r = s.post(f"{BASE_URL}/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    tok = r.json().get("access_token") or r.json().get("token")
    if tok:
        s.headers["Authorization"] = f"Bearer {tok}"
    return s


@pytest.fixture(scope="module")
def owner():
    return login(**OWNER)


def new_user():
    email = f"test_vipf_{uuid.uuid4().hex[:8]}@test.com"
    s = requests.Session()
    r = s.post(f"{BASE_URL}/api/auth/register", json={"email": email, "password": "Test@1234", "name": "TEST_vipframe"})
    assert r.status_code in (200, 201), r.text
    s = login(email, "Test@1234")
    me = s.get(f"{BASE_URL}/api/auth/me").json()
    return s, me


@pytest.mark.parametrize("level,expected", [(1, "/vip/orn3.webp"), (2, "/vip/orn3.webp"), (5, "/vip/orn5.webp"), (9, "/vip/orn9.webp")])
def test_vip_level_grant_sets_frame(owner, level, expected):
    s, me = new_user()
    r = owner.post(f"{BASE_URL}/api/admin/users/{me['user_id']}/vip-level", json={"level": level, "days": 7})
    assert r.status_code == 200, r.text
    me2 = s.get(f"{BASE_URL}/api/auth/me").json()
    assert me2.get("vip_level") == level
    frame = (me2.get("equipped") or {}).get("frame") or {}
    print("level", level, "equipped", me2.get("equipped"))
    bp = s.get(f"{BASE_URL}/api/me/backpack").json()
    print("backpack vip", bp.get("vip"))
    items = {i["slot"]: i for i in (bp.get("vip") or {}).get("items", [])}
    assert "frame" in items and items["frame"]["url"]
    assert frame.get("url"), f"equipped.frame not set after vip-level grant (level {level})"
    assert items["frame"]["equipped"] is True
    if expected:
        assert frame["url"] == items["frame"]["url"]
