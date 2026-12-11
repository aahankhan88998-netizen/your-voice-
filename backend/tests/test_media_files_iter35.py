# Media file serving regression: storage namespace fallback (avatars, covers, backgrounds) + avatar upload
import os, io, pytest, requests

BASE_URL = os.environ.get('REACT_APP_BACKEND_URL').rstrip('/')
URLS = [l.strip() for l in open('/tmp/urls.txt').read().splitlines() if l.strip()] if os.path.exists('/tmp/urls.txt') else []
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8ff3f0005fe02fea7d6a4b20000000049454e44ae426082")


def login(email, pw):
    s = requests.Session()
    r = s.post(f"{BASE_URL}/api/auth/login", json={"email": email, "password": pw})
    if r.status_code != 200:
        pytest.skip(f"login failed {email}")
    return s


@pytest.fixture(scope="module")
def owner():
    return login("owner@ktvroom.com", "Owner@123")


@pytest.mark.parametrize("url", URLS)
def test_db_referenced_file_loads(owner, url):
    r = owner.get(f"{BASE_URL}{url}")
    assert r.status_code == 200, f"{url} -> {r.status_code}"
    assert r.headers.get("content-type", "").startswith("image/")
    assert len(r.content) > 100


def test_ceo_profile_picture_loads(owner):
    r = owner.get(f"{BASE_URL}/api/users/user_af4e338e9f8c")
    assert r.status_code == 200
    d = r.json()
    pic = d.get("picture") or (d.get("user") or {}).get("picture")
    assert pic and pic.startswith("/api/files/")
    img = owner.get(f"{BASE_URL}{pic}")
    assert img.status_code == 200 and len(img.content) > 100


def test_file_requires_auth():
    if not URLS:
        pytest.skip()
    r = requests.get(f"{BASE_URL}{URLS[0]}")
    assert r.status_code == 401


def test_upload_avatar_then_fetch():
    s = login("homeb@test.com", "Test@123")
    me = s.get(f"{BASE_URL}/api/auth/me").json()
    old = me.get("picture")
    r = s.patch(f"{BASE_URL}/api/me", files={"avatar": ("TEST_a.png", io.BytesIO(PNG), "image/png")})
    assert r.status_code == 200, r.text
    d = r.json()
    pic = d.get("picture") or (d.get("user") or {}).get("picture")
    assert pic and pic.startswith("/api/files/") and pic != old
    g = s.get(f"{BASE_URL}{pic}")
    assert g.status_code == 200 and g.content == PNG
