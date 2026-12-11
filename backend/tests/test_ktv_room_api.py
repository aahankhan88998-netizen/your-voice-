"""KTV Room app backend regression tests (auth, rooms, seats, gifts, KTV queue, lock, social, inbox, admin, covers, websocket)."""
import io
import json
import asyncio
import pytest
import requests
import websockets
from conftest import API, BASE_URL, OWNER, login, new_user, new_room, track


# ---------- Auth ----------
class TestAuth:
    def test_register_me_logout(self):
        s = new_user("auth")
        assert s.me["coins"] > 0 and s.me["role"] == "user"
        assert len(s.me["display_id"]) == 6 and s.me["display_id"].isdigit()
        assert "access_token" in s.cookies.get_dict()
        r = s.get(f"{API}/auth/me")
        assert r.status_code == 200 and r.json()["email"] == s.email
        s.post(f"{API}/auth/logout")
        s.cookies.clear()
        assert s.get(f"{API}/auth/me").status_code == 401

    def test_owner_unlimited(self, owner):
        me = owner.get(f"{API}/auth/me").json()
        assert me["role"] == "owner" and me["unlimited"] is True

    def test_bad_login(self):
        r = requests.post(f"{API}/auth/login", json={"email": OWNER["email"], "password": "wrong"})
        assert r.status_code == 401

    def test_duplicate_register(self):
        s = new_user("dup")
        r = requests.post(f"{API}/auth/register", json={"email": s.email, "password": "Test@1234", "name": "x"})
        assert r.status_code == 400

    def test_login_brute_force_lockout(self):
        s = new_user("lock")
        codes = [requests.post(f"{API}/auth/login", json={"email": s.email, "password": "bad"}).status_code for _ in range(6)]
        assert codes[:5] == [401] * 5 and codes[5] == 429, codes


# ---------- Rooms listing / creation / modes ----------
class TestRooms:
    def test_seeded_rooms(self, owner):
        rooms = owner.get(f"{API}/rooms").json()
        names = {r["name"]: r["mode"] for r in rooms}
        assert names.get("Black Heart KTV") == "ktv"
        assert names.get("Dil Ki Baatein") == "chat"
        assert names.get("Madhur Sangeet") == "singing"
        for m in ("ktv", "chat", "singing"):
            assert all(r["mode"] == m for r in owner.get(f"{API}/rooms", params={"mode": m}).json())

    def test_create_room_and_state(self):
        u = new_user("rc")
        rid = new_room(u, "ktv")
        mine = u.get(f"{API}/rooms", params={"mine": "true"}).json()
        assert any(r["room_id"] == rid for r in mine)
        assert u.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
        st = u.get(f"{API}/rooms/{rid}/state").json()
        assert st["room"]["mode"] == "ktv" and len(st["seats"]) == 9 and st["is_staff"] is True
        assert any(m["type"] == "enter" and "Welcome" in m["text"] for m in st["messages"])

    def test_invalid_mode(self, owner):
        assert owner.post(f"{API}/rooms", json={"name": "TEST_x", "mode": "disco"}).status_code == 400

    def test_state_requires_enter(self):
        a, b = new_user("se1"), new_user("se2")
        rid = new_room(a)
        assert b.get(f"{API}/rooms/{rid}/state").status_code == 423


# ---------- Seats / requests / chat ----------
class TestSeats:
    def test_host_seat_and_request_flow(self, owner):
        host = new_user("host")
        rid = new_room(host, "chat")
        u = new_user("guest")
        host.post(f"{API}/rooms/{rid}/enter", json={})
        u.post(f"{API}/rooms/{rid}/enter", json={})
        r = u.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0})
        assert r.status_code == 403
        assert host.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0}).json()["status"] == "seated"
        assert u.post(f"{API}/rooms/{rid}/seat/take", json={"index": 3}).json()["status"] == "requested"
        st = host.get(f"{API}/rooms/{rid}/state").json()
        assert len(st["requests"]) == 1
        req_id = st["requests"][0]["id"]
        r = host.post(f"{API}/rooms/{rid}/requests/{req_id}/approve")
        assert r.status_code == 200 and r.json()["seat_index"] == 3
        st = u.get(f"{API}/rooms/{rid}/state").json()
        assert st["seats"][3]["user_id"] == u.me["user_id"]
        assert st["seats"][0]["user_id"] == host.me["user_id"]
        # mic
        assert u.post(f"{API}/rooms/{rid}/mic", json={"on": True}).status_code == 200
        assert u.get(f"{API}/rooms/{rid}/state").json()["seats"][3]["mic"] is True
        # chat
        assert u.post(f"{API}/rooms/{rid}/chat", json={"text": "TEST_hello"}).status_code == 200
        msgs = host.get(f"{API}/rooms/{rid}/state").json()["messages"]
        assert any(m["type"] == "chat" and m["text"] == "TEST_hello" for m in msgs)
        # site owner can sit on host seat of any room (move host away first)
        owner.post(f"{API}/rooms/{rid}/enter", json={})
        host.post(f"{API}/rooms/{rid}/seat/leave")
        assert owner.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0}).json()["status"] == "seated"
        owner.post(f"{API}/rooms/{rid}/leave")

    def test_mic_without_seat(self):
        u = new_user("mic")
        rid = new_room(u)
        u.post(f"{API}/rooms/{rid}/enter", json={})
        assert u.post(f"{API}/rooms/{rid}/mic", json={"on": True}).status_code == 400


# ---------- Gifts ----------
class TestGifts:
    def test_gift_flow(self, owner):
        host = new_user("ghost")
        rid = new_room(host)
        g = new_user("giver")
        host.post(f"{API}/rooms/{rid}/enter", json={})
        g.post(f"{API}/rooms/{rid}/enter", json={})
        host.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0})
        r = g.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": host.me["user_id"], "gift_id": "rose", "count": 1})
        assert r.status_code == 200 and r.json()["coins"] == 4990
        st = host.get(f"{API}/rooms/{rid}/state").json()
        assert any(m["type"] == "gift" for m in st["messages"])
        assert st["me"]["charm"] == 10
        r = g.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": host.me["user_id"], "gift_id": "castle", "count": 1})
        assert r.status_code == 400 and "coins" in r.json()["detail"].lower()
        before = owner.get(f"{API}/auth/me").json()["coins"]
        owner.post(f"{API}/rooms/{rid}/enter", json={})
        r = owner.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": host.me["user_id"], "gift_id": "castle", "count": 1})
        assert r.status_code == 200
        assert owner.get(f"{API}/auth/me").json()["coins"] == before
        owner.post(f"{API}/rooms/{rid}/leave")


# ---------- KTV queue ----------
class TestKTV:
    def test_queue_rules(self):
        host = new_user("khost")
        rid = new_room(host, "ktv")
        u = new_user("ksing")
        host.post(f"{API}/rooms/{rid}/enter", json={})
        u.post(f"{API}/rooms/{rid}/enter", json={})
        songs = u.get(f"{API}/songs").json()
        ids = [s["song_id"] for s in songs if s["sample"]]
        assert len(ids) >= 3
        r = u.post(f"{API}/rooms/{rid}/queue", json={"song_id": ids[0]})
        assert r.status_code == 400 and "apply for seat" in r.json()["detail"]
        host.post(f"{API}/rooms/{rid}/seat/take", json={"index": 1})
        for sid in ids[:3]:
            assert host.post(f"{API}/rooms/{rid}/queue", json={"song_id": sid}).status_code == 200
        st = host.get(f"{API}/rooms/{rid}/state").json()
        assert st["current_song"]["song_id"] == ids[0] and st["current_song"]["song"]["lyrics"]
        assert len(st["queue"]) == 2
        r = host.post(f"{API}/rooms/{rid}/queue", json={"song_id": ids[0]})
        assert r.status_code == 400 and "max 2" in r.json()["detail"]
        # switch to chat mode clears queue and rejects
        assert host.patch(f"{API}/rooms/{rid}", json={"mode": "chat"}).status_code == 200
        st = host.get(f"{API}/rooms/{rid}/state").json()
        assert st["room"]["mode"] == "chat" and st["current_song"] is None and st["queue"] == []
        r = host.post(f"{API}/rooms/{rid}/queue", json={"song_id": ids[0]})
        assert r.status_code == 400 and "chat mode" in r.json()["detail"]


# ---------- Lock / PIN ----------
class TestLock:
    def test_lock_pin(self):
        host = new_user("lhost")
        rid = new_room(host)
        u = new_user("lguest")
        assert host.patch(f"{API}/rooms/{rid}", json={"locked": True}).status_code == 400
        assert host.patch(f"{API}/rooms/{rid}", json={"pin": "12a4", "locked": True}).status_code == 400
        assert host.patch(f"{API}/rooms/{rid}", json={"pin": "1234", "locked": True}).status_code == 200
        assert u.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 423
        assert u.post(f"{API}/rooms/{rid}/enter", json={"pin": "0000"}).status_code == 423
        assert u.post(f"{API}/rooms/{rid}/enter", json={"pin": "1234"}).status_code == 200
        assert u.patch(f"{API}/rooms/{rid}", json={"locked": False}).status_code == 403
        assert host.patch(f"{API}/rooms/{rid}", json={"locked": False}).status_code == 200


# ---------- Social: search / follow / DM ----------
class TestSocial:
    def test_search_follow_dm(self):
        a, b = new_user("sa"), new_user("sb")
        res = a.get(f"{API}/users/search", params={"q": b.me["display_id"]}).json()
        assert any(x["user_id"] == b.me["user_id"] for x in res)
        assert len(a.get(f"{API}/users/search", params={"q": "TEST_sb"}).json()) >= 1
        assert a.post(f"{API}/users/{b.me['user_id']}/follow").json()["is_following"] is True
        prof = a.get(f"{API}/users/{b.me['user_id']}").json()
        assert prof["followers"] == 1 and prof["is_following"] is True
        assert a.post(f"{API}/users/{b.me['user_id']}/follow").json()["is_following"] is False
        assert a.get(f"{API}/users/{b.me['user_id']}").json()["followers"] == 0
        assert a.post(f"{API}/users/{a.me['user_id']}/follow").status_code == 400
        # DM
        assert a.post(f"{API}/dm/{b.me['user_id']}", json={"text": "TEST_hi"}).status_code == 200
        a.post(f"{API}/dm/{b.me['user_id']}", json={"text": "TEST_hi2"})
        inbox = b.get(f"{API}/inbox").json()
        conv = next(c for c in inbox if c["user"]["user_id"] == a.me["user_id"])
        assert conv["unread"] == 2 and conv["last_text"] == "TEST_hi2"
        th = b.get(f"{API}/dm/{a.me['user_id']}").json()
        assert [m["text"] for m in th["messages"]] == ["TEST_hi", "TEST_hi2"]
        conv = next(c for c in b.get(f"{API}/inbox").json() if c["user"]["user_id"] == a.me["user_id"])
        assert conv["unread"] == 0


# ---------- Owner / admin panel ----------
class TestAdmin:
    def test_owner_actions(self, owner):
        adm, tgt = new_user("adm"), new_user("tgt")
        assert owner.post(f"{API}/admin/users/{adm.me['user_id']}/role", json={"role": "admin"}).status_code == 200
        assert adm.get(f"{API}/auth/me").json()["role"] == "admin"
        # admin cannot grant admin / send coins
        assert adm.post(f"{API}/admin/users/{tgt.me['user_id']}/role", json={"role": "admin"}).status_code == 403
        assert adm.post(f"{API}/admin/users/{tgt.me['user_id']}/coins", json={"amount": 10}).status_code == 403
        # admin can give VIP
        assert adm.post(f"{API}/admin/users/{tgt.me['user_id']}/vip", json={"value": True}).status_code == 200
        assert tgt.get(f"{API}/auth/me").json()["vip"] is True
        # owner send coins
        assert owner.post(f"{API}/admin/users/{tgt.me['user_id']}/coins", json={"amount": 250}).status_code == 200
        assert tgt.get(f"{API}/auth/me").json()["coins"] == 5250
        # owner cannot be changed
        assert owner.post(f"{API}/admin/users/{owner.me['user_id']}/ban", json={"value": True}).status_code == 400
        # normal user blocked
        assert tgt.get(f"{API}/admin/users").status_code == 403
        # ban
        assert owner.post(f"{API}/admin/users/{tgt.me['user_id']}/ban", json={"value": True}).status_code == 200
        r = tgt.get(f"{API}/auth/me")
        assert r.status_code == 403 and r.json()["detail"] == "Your ID has been banned"
        r = requests.post(f"{API}/auth/login", json={"email": tgt.email, "password": "Test@1234"})
        assert r.status_code == 403
        owner.post(f"{API}/admin/users/{tgt.me['user_id']}/ban", json={"value": False})
        assert tgt.get(f"{API}/auth/me").status_code == 200
        owner.post(f"{API}/admin/users/{adm.me['user_id']}/role", json={"role": "user"})
        assert adm.get(f"{API}/auth/me").json()["role"] == "user"

    def test_song_upload_requires_staff(self):
        u = new_user("su")
        r = u.post(f"{API}/songs", data={"title": "x"}, files={"audio": ("a.mp3", b"ID3", "audio/mpeg")})
        assert r.status_code == 403


# ---------- Covers (object storage) ----------
class TestCovers:
    def test_cover_upload_like(self):
        u = new_user("cov")
        r = u.post(f"{API}/covers", data={"title": "TEST_cover"}, files={"audio": ("c.webm", b"\x1aE\xdf\xa3" + b"0" * 2000, "audio/webm")})
        assert r.status_code == 200, r.text
        c = r.json()
        track("cover", c["cover_id"])
        assert c["audio_url"].startswith("/api/files/")
        f = u.get(f"{BASE_URL}{c['audio_url']}")
        assert f.status_code == 200 and len(f.content) > 1000
        assert u.post(f"{API}/covers/{c['cover_id']}/like").json() == {"liked": True, "likes": 1}
        assert u.post(f"{API}/covers/{c['cover_id']}/like").json() == {"liked": False, "likes": 0}
        bad = u.post(f"{API}/covers", data={"title": "x"}, files={"audio": ("c.txt", b"hi", "text/plain")})
        assert bad.status_code == 400


# ---------- WebSocket signaling ----------
WS = BASE_URL.replace("https://", "wss://").replace("http://", "ws://")


def cookie_hdr(s):
    return "; ".join(f"{k}={v}" for k, v in s.cookies.get_dict().items())


class TestWebSocket:
    def test_ws_flow(self):
        a, b = new_user("wa"), new_user("wb")
        rid = new_room(a)
        url = f"{WS}/api/ws/rooms/{rid}"

        async def run():
            # not entered -> rejected
            rejected = False
            try:
                async with websockets.connect(url, additional_headers={"Cookie": cookie_hdr(b)}) as w:
                    await asyncio.wait_for(w.recv(), 5)
            except Exception as e:
                rejected = True
                print("reject:", type(e).__name__, e)
            assert rejected
            a.post(f"{API}/rooms/{rid}/enter", json={})
            b.post(f"{API}/rooms/{rid}/enter", json={})
            async with websockets.connect(url, additional_headers={"Cookie": cookie_hdr(a)}) as wa:
                m = json.loads(await asyncio.wait_for(wa.recv(), 5))
                assert m["type"] == "peers" and m["you"] == a.me["user_id"]
                async with websockets.connect(url, additional_headers={"Cookie": cookie_hdr(b)}) as wb:
                    m = json.loads(await asyncio.wait_for(wb.recv(), 5))
                    assert m["type"] == "peers" and a.me["user_id"] in m["peers"]
                    m = json.loads(await asyncio.wait_for(wa.recv(), 5))
                    assert m == {"type": "peer-joined", "peer": b.me["user_id"]}
                    await wb.send(json.dumps({"type": "signal", "to": a.me["user_id"], "data": {"description": {"type": "offer", "sdp": "x"}}}))
                    m = json.loads(await asyncio.wait_for(wa.recv(), 5))
                    assert m["type"] == "signal" and m["from"] == b.me["user_id"]
                    await asyncio.to_thread(a.post, f"{API}/rooms/{rid}/chat", json={"text": "TEST_ws"})
                    m = json.loads(await asyncio.wait_for(wb.recv(), 5))
                    assert m["type"] == "refresh"
        asyncio.run(run())
