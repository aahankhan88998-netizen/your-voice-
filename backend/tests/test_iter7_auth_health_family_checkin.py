# Iteration 7: backend health after server.py corruption fix, Google session endpoint, room WS regression, Family check-in + group bonus + ranking
import asyncio
import json
import pytest
import requests
import websockets
from conftest import API, BASE_URL, OWNER, login, new_user, new_room, track


# ---- Health / auth (bug: 520 via Cloudflare) ----
class TestHealthAuth:
    def test_me_without_cookie_401(self):
        r = requests.get(f"{API}/auth/me")
        assert r.status_code == 401, r.text

    def test_google_session_fake_id_clean_4xx(self):
        r = requests.post(f"{API}/auth/google/session", json={"session_id": "fake_session_xyz"})
        assert 400 <= r.status_code < 500, (r.status_code, r.text)

    def test_google_session_missing_body_422(self):
        r = requests.post(f"{API}/auth/google/session", json={})
        assert r.status_code == 422

    def test_owner_login(self):
        s = login(OWNER["email"], OWNER["password"])
        assert s.me["email"] == OWNER["email"]
        assert "access_token" in s.cookies
        me = s.get(f"{API}/auth/me")
        assert me.status_code == 200 and me.json()["role"] == "owner"


# ---- Room + WebSocket regression ----
def ws_url(rid):
    return BASE_URL.replace("https://", "wss://").replace("http://", "ws://") + f"/api/ws/rooms/{rid}"


async def _ws_flow(host, guest, rid):
    h_cookie = f"access_token={host.cookies.get('access_token')}"
    g_cookie = f"access_token={guest.cookies.get('access_token')}"
    async with websockets.connect(ws_url(rid), additional_headers={"Cookie": h_cookie}) as wh:
        first = json.loads(await asyncio.wait_for(wh.recv(), 10))
        assert first["type"] == "peers" and first["you"] == host.me["user_id"]
        async with websockets.connect(ws_url(rid), additional_headers={"Cookie": g_cookie}) as wg:
            gfirst = json.loads(await asyncio.wait_for(wg.recv(), 10))
            assert gfirst["type"] == "peers" and host.me["user_id"] in gfirst["peers"]
            got_join = False
            for _ in range(5):
                m = json.loads(await asyncio.wait_for(wh.recv(), 10))
                if m["type"] == "peer-joined" and m["peer"] == guest.me["user_id"]:
                    got_join = True
                    break
            assert got_join
            # chat should trigger refresh to sockets
            r = guest.post(f"{API}/rooms/{rid}/chat", json={"text": "TEST_ws_chat"})
            assert r.status_code == 200
            got_refresh = False
            for _ in range(5):
                m = json.loads(await asyncio.wait_for(wh.recv(), 10))
                if m["type"] == "refresh":
                    got_refresh = True
                    break
            assert got_refresh
            await wh.send(json.dumps({"type": "signal", "to": guest.me["user_id"], "data": {"x": 1}}))
            for _ in range(5):
                m = json.loads(await asyncio.wait_for(wg.recv(), 10))
                if m["type"] == "signal":
                    assert m["from"] == host.me["user_id"] and m["data"] == {"x": 1}
                    return True
    return False


class TestRoomWS:
    def test_ws_rejects_without_presence(self):
        async def run():
            u = new_user("wsno")
            rid = new_room(new_user("wsnohost"))
            async with websockets.connect(ws_url(rid), additional_headers={"Cookie": f"access_token={u.cookies.get('access_token')}"}) as w:
                try:
                    await asyncio.wait_for(w.recv(), 10)
                except websockets.ConnectionClosed as e:
                    return e.rcvd.code if e.rcvd else None
            return None
        assert asyncio.run(run()) == 4401

    def test_room_enter_seat_chat_ws(self):
        host, guest = new_user("wshost"), new_user("wsguest")
        rid = new_room(host)
        assert host.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
        assert guest.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
        assert host.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0}).json()["status"] == "seated"
        st = guest.post(f"{API}/rooms/{rid}/seat/take", json={"index": 2})
        assert st.status_code == 200 and st.json()["status"] in ("seated", "requested")
        assert asyncio.run(_ws_flow(host, guest, rid)) is True


# ---- Family check-in ----
@pytest.fixture(scope="module")
def fam():
    a, b, c = new_user("famA"), new_user("famB"), new_user("famC")
    r = a.post(f"{API}/families", json={"name": "TEST_CheckFam", "slogan": "TEST"})
    assert r.status_code == 200, r.text
    fid = r.json()["family_id"]
    track("family", fid)
    for u in (b, c):
        assert u.post(f"{API}/families/{fid}/join").status_code == 200
        assert a.post(f"{API}/families/{fid}/requests/{u.me['user_id']}/approve").status_code == 200
    return {"fid": fid, "a": a, "b": b, "c": c}


def coins(s):
    return s.get(f"{API}/auth/me").json()["coins"]


class TestFamilyCheckin:
    def test_mine_initial_fields(self, fam):
        d = fam["a"].get(f"{API}/families/mine").json()
        assert d["count"] == 3 and d["heat"] == 0
        assert d["checked_ids"] == [] and d["checked_in"] is False and d["bonus_today"] is False
        assert d["checkin"] == {"coins": 50, "heat": 10, "bonus": 100}

    def test_non_member_403(self, fam):
        x = new_user("famX")
        r = x.post(f"{API}/families/{fam['fid']}/checkin")
        assert r.status_code == 403

    def test_checkin_flow_and_group_bonus(self, fam):
        a, b, c, fid = fam["a"], fam["b"], fam["c"], fam["fid"]
        ca0, cb0, cc0 = coins(a), coins(b), coins(c)
        # A: 1/3 -> no bonus
        r = a.post(f"{API}/families/{fid}/checkin")
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["coins"] == 50 and j["heat"] == 10 and j["bonus"] == 0
        assert j["family"]["heat"] == 10 and j["family"]["checked_in"] is True and j["family"]["bonus_today"] is False
        assert coins(a) == ca0 + 50
        # duplicate
        r2 = a.post(f"{API}/families/{fid}/checkin")
        assert r2.status_code == 400
        assert coins(a) == ca0 + 50
        # B: 2/3 > half -> bonus to A and B
        j = b.post(f"{API}/families/{fid}/checkin").json()
        assert j["bonus"] == 100 and j["family"]["bonus_today"] is True and j["family"]["heat"] == 20
        assert coins(a) == ca0 + 150
        assert coins(b) == cb0 + 150
        assert coins(c) == cc0
        # C after unlock -> immediate bonus
        j = c.post(f"{API}/families/{fid}/checkin").json()
        assert j["bonus"] == 100 and j["family"]["heat"] == 30
        assert coins(c) == cc0 + 150
        assert coins(a) == ca0 + 150  # A not paid twice
        d = a.get(f"{API}/families/mine").json()
        assert d["heat"] == 30 and set(d["checked_ids"]) == {a.me["user_id"], b.me["user_id"], c.me["user_id"]}
        assert d["bonus_today"] is True

    def test_ranking_sorted(self, fam):
        r = fam["a"].get(f"{API}/families/ranking")
        assert r.status_code == 200
        rows = r.json()
        heats = [x["heat"] for x in rows]
        assert heats == sorted(heats, reverse=True)
        mine = [x for x in rows if x["family_id"] == fam["fid"]]
        assert mine and mine[0]["heat"] == 30 and mine[0]["count"] == 3
        assert "_id" not in rows[0]

    def test_ranking_requires_auth(self):
        assert requests.get(f"{API}/families/ranking").status_code == 401


class TestTwoMemberFamily:
    # N=2 -> need 2 checked (2*2>2 is False with 1)
    def test_two_member_bonus_threshold(self):
        a, b = new_user("fam2A"), new_user("fam2B")
        fid = a.post(f"{API}/families", json={"name": "TEST_Fam2"}).json()["family_id"]
        track("family", fid)
        b.post(f"{API}/families/{fid}/join")
        a.post(f"{API}/families/{fid}/requests/{b.me['user_id']}/approve")
        assert a.post(f"{API}/families/{fid}/checkin").json()["bonus"] == 0
        assert b.post(f"{API}/families/{fid}/checkin").json()["bonus"] == 100

    def test_single_member_family_gets_bonus(self):
        a = new_user("fam1A")
        fid = a.post(f"{API}/families", json={"name": "TEST_Fam1"}).json()["family_id"]
        track("family", fid)
        c0 = coins(a)
        j = a.post(f"{API}/families/{fid}/checkin").json()
        assert j["bonus"] == 100 and coins(a) == c0 + 150
