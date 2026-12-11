# Iteration 32: Home quick (My Room / friends online) + Ranking (room/family) + self-gift + owner panel regression
import os
import time
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
OWNER = {"email": "owner@ktvroom.com", "password": "Owner@123"}
HOMEB = {"email": "homeb@test.com", "password": "Test@123"}
OWNER_ROOM = "bae6e3b35177463ab0cc32fa606303ee"


def login(creds):
    s = requests.Session()
    r = s.post(f"{BASE_URL}/api/auth/login", json=creds)
    if r.status_code != 200:
        pytest.skip(f"login failed {creds['email']}: {r.status_code} {r.text[:100]}")
    tok = r.json().get("access_token") or r.json().get("token")
    if tok:
        s.headers["Authorization"] = f"Bearer {tok}"
    return s


@pytest.fixture(scope="module")
def owner():
    return login(OWNER)


@pytest.fixture(scope="module")
def homeb():
    return login(HOMEB)


@pytest.fixture(scope="module")
def owner_id(owner):
    return owner.get(f"{BASE_URL}/api/auth/me").json()["user_id"]


# --- /home/quick ---
class TestHomeQuick:
    def test_owner_rooms_mine_first(self, owner):
        r = owner.get(f"{BASE_URL}/api/home/quick")
        assert r.status_code == 200, r.text
        d = r.json()
        assert isinstance(d["rooms"], list) and isinstance(d["friends_online"], list)
        assert d["rooms"], "owner should have own room"
        assert d["rooms"][0]["relation"] == "mine"
        assert d["rooms"][0]["room_id"] == OWNER_ROOM
        rels = [c["relation"] for c in d["rooms"]]
        order = {"mine": 0, "following": 1, "admin": 2}
        assert [order[x] for x in rels] == sorted(order[x] for x in rels)
        for c in d["rooms"]:
            assert "_id" not in c and "display_id" in c and "online" in c

    def test_homeb_sees_following_owner_room(self, homeb, owner_id):
        d = homeb.get(f"{BASE_URL}/api/home/quick").json()
        fol = [c for c in d["rooms"] if c["relation"] == "following"]
        assert any(c["room_id"] == OWNER_ROOM for c in fol), [c["room_id"] for c in d["rooms"]]

    def test_friends_online_after_owner_enters(self, owner, homeb, owner_id):
        e = owner.post(f"{BASE_URL}/api/rooms/{OWNER_ROOM}/enter", json={})
        assert e.status_code == 200, e.text
        d = homeb.get(f"{BASE_URL}/api/home/quick").json()
        f = [x for x in d["friends_online"] if x["user"]["user_id"] == owner_id]
        assert f, d["friends_online"]
        assert f[0]["room_id"] == OWNER_ROOM
        assert f[0]["room_name"]
        assert "password_hash" not in f[0]["user"]
        assert all(not x["room_id"].startswith("sheep_") for x in d["friends_online"])
        # unique users
        ids = [x["user"]["user_id"] for x in d["friends_online"]]
        assert len(ids) == len(set(ids))

    def test_friends_online_owner_not_self(self, owner, owner_id):
        d = owner.get(f"{BASE_URL}/api/home/quick").json()
        assert all(x["user"]["user_id"] != owner_id for x in d["friends_online"])

    def test_unauth(self):
        r = requests.get(f"{BASE_URL}/api/home/quick")
        assert r.status_code == 401


# --- leaderboard ---
class TestLeaderboard:
    @pytest.mark.parametrize("period", ["daily", "weekly", "all"])
    def test_room_board(self, owner, period):
        r = owner.get(f"{BASE_URL}/api/leaderboard", params={"kind": "room", "period": period})
        assert r.status_code == 200, r.text
        rows = r.json()
        assert isinstance(rows, list)
        vals = [x["value"] for x in rows]
        assert vals == sorted(vals, reverse=True)
        for x in rows:
            assert "room_id" in x["room"] and "name" in x["room"]

    @pytest.mark.parametrize("kind", ["wealth", "charm"])
    @pytest.mark.parametrize("period", ["daily", "weekly", "all"])
    def test_user_boards(self, owner, kind, period):
        r = owner.get(f"{BASE_URL}/api/leaderboard", params={"kind": kind, "period": period})
        assert r.status_code == 200, r.text
        for x in r.json():
            assert "user_id" in x["user"] and "value" in x

    def test_invalid_kind(self, owner):
        assert owner.get(f"{BASE_URL}/api/leaderboard", params={"kind": "xyz"}).status_code == 400

    def test_family_ranking(self, owner):
        r = owner.get(f"{BASE_URL}/api/families/ranking")
        assert r.status_code == 200
        rows = r.json()
        heats = [x["heat"] for x in rows]
        assert heats == sorted(heats, reverse=True)
        for x in rows:
            assert {"family_id", "name", "count", "heat"} <= set(x)


# --- regression: owner panel & self-gift ---
class TestRegression:
    def test_self_gift(self, owner, owner_id):
        gifts = owner.get(f"{BASE_URL}/api/gifts").json()
        gl = gifts if isinstance(gifts, list) else gifts.get("gifts", [])
        assert gl
        g = sorted(gl, key=lambda x: x.get("price", 0))[0]
        gid = g.get("gift_id") or g.get("id")
        r = owner.post(f"{BASE_URL}/api/rooms/{OWNER_ROOM}/gift", json={"to_user_id": owner_id, "gift_id": gid, "count": 1})
        assert r.status_code == 200, r.text
