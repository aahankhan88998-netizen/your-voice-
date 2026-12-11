# Phase 3: seats(8+host), invites, ludo, singing queue, DM media, profile bg, entry effect, store
import io
import struct
import zlib
import pytest
from conftest import API, new_user, new_room, track, login, OWNER


def png_bytes():
    raw = b"\x00\xff\x00\x00"
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def wav_bytes():
    data = b"\x00\x00" * 800
    return (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16)
            + b"data" + struct.pack("<I", len(data)) + data)


@pytest.fixture(scope="module")
def ctx():
    a, b, c = new_user("ownerA"), new_user("userB"), new_user("userC")
    rid = new_room(a, "chat", "TEST_phase3_chat")
    for s in (a, b, c):
        assert s.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    return {"a": a, "b": b, "c": c, "rid": rid}


# --- seats ---
def test_seat_count_9(ctx):
    st = ctx["a"].get(f"{API}/rooms/{ctx['rid']}/state").json()
    assert len(st["seats"]) == 9
    assert [s["index"] for s in st["seats"]] == list(range(9))


def test_seat_index_9_invalid(ctx):
    r = ctx["a"].post(f"{API}/rooms/{ctx['rid']}/seat/take", json={"index": 9})
    assert r.status_code == 422


# --- invites ---
def test_invite_non_staff_forbidden(ctx):
    r = ctx["b"].post(f"{API}/rooms/{ctx['rid']}/invite", json={"user_id": ctx["c"].me["user_id"], "index": 2})
    assert r.status_code == 403


def test_invite_decline(ctx):
    a, c, rid = ctx["a"], ctx["c"], ctx["rid"]
    assert a.post(f"{API}/rooms/{rid}/invite", json={"user_id": c.me["user_id"], "index": 3}).status_code == 200
    st = c.get(f"{API}/rooms/{rid}/state").json()
    assert st["my_invite"] and st["my_invite"]["seat_index"] == 3
    assert c.post(f"{API}/rooms/{rid}/invite/decline").status_code == 200
    st = c.get(f"{API}/rooms/{rid}/state").json()
    assert st["my_invite"] is None
    assert st["seats"][3]["user_id"] is None


def test_invite_accept_seats_user(ctx):
    a, b, rid = ctx["a"], ctx["b"], ctx["rid"]
    assert a.post(f"{API}/rooms/{rid}/invite", json={"user_id": b.me["user_id"], "index": 2}).status_code == 200
    assert b.get(f"{API}/rooms/{rid}/state").json()["my_invite"]["seat_index"] == 2
    assert b.post(f"{API}/rooms/{rid}/invite/accept").status_code == 200
    st = b.get(f"{API}/rooms/{rid}/state").json()
    assert st["seats"][2]["user_id"] == b.me["user_id"]
    assert st["my_invite"] is None


def test_invite_host_seat_rejected(ctx):
    r = ctx["a"].post(f"{API}/rooms/{ctx['rid']}/invite", json={"user_id": ctx["c"].me["user_id"], "index": 0})
    assert r.status_code == 422


def test_invite_answer_none_pending(ctx):
    assert ctx["c"].post(f"{API}/rooms/{ctx['rid']}/invite/accept").status_code == 404


# --- ludo ---
def test_ludo_start_requires_staff_and_2(ctx):
    a, b, rid = ctx["a"], ctx["b"], ctx["rid"]
    assert b.post(f"{API}/rooms/{rid}/ludo/start").status_code == 403
    # only B seated -> 400
    assert a.post(f"{API}/rooms/{rid}/ludo/start").status_code == 400


def test_ludo_flow(ctx):
    a, b, rid = ctx["a"], ctx["b"], ctx["rid"]
    assert a.post(f"{API}/rooms/{rid}/seat/take", json={"index": 0}).json()["status"] == "seated"
    r = a.post(f"{API}/rooms/{rid}/ludo/start")
    assert r.status_code == 200, r.text
    g = r.json()
    assert [p["user_id"] for p in g["players"]] == [a.me["user_id"], b.me["user_id"]]
    assert g["turn"] == 0 and g["status"] == "playing"
    assert b.post(f"{API}/rooms/{rid}/ludo/roll").status_code == 403
    assert a.post(f"{API}/rooms/{rid}/ludo/move", json={"token": 0}).status_code == 403
    sess = {a.me["user_id"]: a, b.me["user_id"]: b}
    moved = False
    for _ in range(80):
        g = a.get(f"{API}/rooms/{rid}/state").json()["ludo"]
        cur = sess[g["players"][g["turn"]]["user_id"]]
        g2 = cur.post(f"{API}/rooms/{rid}/ludo/roll").json()
        if g2["rolled"]:
            assert g2["dice"] == 6 or any(t >= 0 for t in g2["players"][g2["turn"]]["tokens"])
            assert cur.post(f"{API}/rooms/{rid}/ludo/roll").status_code == 400
            assert cur.post(f"{API}/rooms/{rid}/ludo/move", json={"token": 5}).status_code == 422
            toks = g2["players"][g2["turn"]]["tokens"]
            tok = next(i for i, t in enumerate(toks) if (t == -1 and g2["dice"] == 6) or (0 <= t and t + g2["dice"] <= 56))
            m = cur.post(f"{API}/rooms/{rid}/ludo/move", json={"token": tok})
            assert m.status_code == 200, m.text
            moved = True
            break
        else:
            assert g2["dice"] is None and g2["turn"] != g["turn"]
    assert moved
    st = a.get(f"{API}/rooms/{rid}/state").json()
    assert any(t >= 0 for p in st["ludo"]["players"] for t in p["tokens"])
    assert b.post(f"{API}/rooms/{rid}/ludo/end").status_code == 403
    assert a.post(f"{API}/rooms/{rid}/ludo/end").status_code == 200
    assert a.get(f"{API}/rooms/{rid}/state").json()["ludo"] is None


# --- singing mode queue for non-seated member ---
def test_singing_queue_non_seated(ctx):
    c = ctx["c"]
    d = new_user("singHost")
    rid = new_room(d, "singing", "TEST_singing_room")
    d.post(f"{API}/rooms/{rid}/enter", json={})
    c.post(f"{API}/rooms/{rid}/enter", json={})
    songs = c.get(f"{API}/songs").json()
    songs = songs if isinstance(songs, list) else songs.get("songs", [])
    assert songs
    r = c.post(f"{API}/rooms/{rid}/queue", json={"song_id": songs[0]["song_id"]})
    assert r.status_code == 200, r.text
    st = c.get(f"{API}/rooms/{rid}/state").json()
    assert st["current_song"] and st["current_song"]["singer_id"] == c.me["user_id"]


# --- DM media ---
def test_dm_image_and_audio(ctx):
    a, b = ctx["a"], ctx["b"]
    uid = b.me["user_id"]
    r = a.post(f"{API}/dm/{uid}/media", data={"kind": "image"}, files={"file": ("x.png", png_bytes(), "image/png")})
    assert r.status_code == 200, r.text
    assert r.json()["media_type"] == "image" and r.json()["media_url"]
    r = a.post(f"{API}/dm/{uid}/media", data={"kind": "audio"}, files={"file": ("v.webm", wav_bytes(), "audio/webm")})
    assert r.status_code == 200, r.text
    assert r.json()["media_type"] == "audio"
    r = a.post(f"{API}/dm/{uid}/media", data={"kind": "video"}, files={"file": ("x.png", png_bytes(), "image/png")})
    assert r.status_code == 400
    msgs = b.get(f"{API}/dm/{a.me['user_id']}").json()["messages"]
    assert {m.get("media_type") for m in msgs} >= {"image", "audio"}


def test_dm_audio_wrong_mime_rejected(ctx):
    r = ctx["a"].post(f"{API}/dm/{ctx['b'].me['user_id']}/media", data={"kind": "audio"}, files={"file": ("x.png", png_bytes(), "image/png")})
    assert r.status_code == 400


# --- profile background ---
def test_profile_bg(ctx):
    a = ctx["a"]
    r = a.patch(f"{API}/me", files={"background": ("bg.png", png_bytes(), "image/png")})
    assert r.status_code == 200, r.text
    assert r.json().get("profile_bg")
    assert a.get(f"{API}/auth/me").json().get("profile_bg")


# --- entry effect store item ---
def test_entry_effect_flow(ctx):
    owner = login(**OWNER)
    c, rid = ctx["c"], ctx["rid"]
    r = owner.post(f"{API}/admin/store", data={"type": "entry", "name": "TEST_entry", "price": "10"},
                   files={"image": ("e.png", png_bytes(), "image/png")})
    assert r.status_code == 200, r.text
    item = r.json()
    track("store", item["item_id"])
    try:
        assert any(i["item_id"] == item["item_id"] for i in c.get(f"{API}/store", params={"type": "entry"}).json())
        assert c.post(f"{API}/store/{item['item_id']}/buy").status_code == 200
        me = c.post(f"{API}/store/{item['item_id']}/equip").json()
        # leave & re-enter (welcome throttled 60s per user per room -> use a fresh room)
        e = new_user("entryHost")
        rid2 = new_room(e, "chat", "TEST_entry_room")
        e.post(f"{API}/rooms/{rid2}/enter", json={})
        assert c.post(f"{API}/rooms/{rid2}/enter", json={}).status_code == 200
        msgs = c.get(f"{API}/rooms/{rid2}/state").json()["messages"]
        ent = [m for m in msgs if m["type"] == "enter" and (m.get("user") or {}).get("user_id") == c.me["user_id"]]
        assert ent and ent[-1].get("entry") == item["image"]
    finally:
        owner.delete(f"{API}/admin/store/{item['item_id']}")


# --- one room per user ---
def test_one_room_per_user(ctx):
    r = ctx["a"].post(f"{API}/rooms", json={"name": "TEST_second", "mode": "chat"})
    assert r.status_code == 200 and r.json()["room_id"] == ctx["rid"] and r.json().get("existing")


# --- regression: chat + gift ---
def test_chat_and_gift(ctx):
    a, b, rid = ctx["a"], ctx["b"], ctx["rid"]
    assert b.post(f"{API}/rooms/{rid}/chat", json={"text": "TEST_hello"}).status_code == 200
    gifts = b.get(f"{API}/gifts").json()
    g = gifts[0] if isinstance(gifts, list) else gifts["gifts"][0]
    gid = g.get("gift_id") or g.get("id")
    r = b.post(f"{API}/rooms/{rid}/gift", json={"gift_id": gid, "to_user_id": a.me["user_id"], "count": 1})
    assert r.status_code == 200, r.text
    msgs = a.get(f"{API}/rooms/{rid}/state").json()["messages"]
    assert any(m["type"] == "chat" and m["text"] == "TEST_hello" for m in msgs)
    assert any(m["type"] == "gift" for m in msgs)


# --- regression: mute / block + invite edge cases ---
def test_mute_block_and_invite_edges(ctx):
    a, c, rid = ctx["a"], ctx["c"], ctx["rid"]
    cid = c.me["user_id"]
    c.post(f"{API}/rooms/{rid}/enter", json={})
    assert a.post(f"{API}/rooms/{rid}/users/{cid}/mute").status_code == 200
    assert c.post(f"{API}/rooms/{rid}/chat", json={"text": "x"}).status_code == 403
    assert a.post(f"{API}/rooms/{rid}/users/{cid}/unmute").status_code == 200
    assert c.post(f"{API}/rooms/{rid}/chat", json={"text": "TEST_ok"}).status_code == 200
    # invite pending, then block -> accept should not seat a blocked user
    assert a.post(f"{API}/rooms/{rid}/invite", json={"user_id": cid, "index": 6}).status_code == 200
    assert a.post(f"{API}/rooms/{rid}/users/{cid}/block").status_code == 200
    assert c.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 403
    r = c.post(f"{API}/rooms/{rid}/invite/accept")
    seats = a.get(f"{API}/rooms/{rid}/state").json()["seats"]
    seated = any(s["user_id"] == cid for s in seats)
    a.post(f"{API}/rooms/{rid}/users/{cid}/unblock")
    if seated:
        a.post(f"{API}/rooms/{rid}/seat/6/kick")
    assert not seated, f"BUG: blocked user accepted invite and got seated (status {r.status_code})"


def test_invite_invalid_action(ctx):
    a, c, rid = ctx["a"], ctx["c"], ctx["rid"]
    a.post(f"{API}/rooms/{rid}/invite", json={"user_id": c.me["user_id"], "index": 7})
    r = c.post(f"{API}/rooms/{rid}/invite/foobar")
    c.post(f"{API}/rooms/{rid}/invite/decline")
    assert r.status_code == 400, f"invalid invite action accepted: {r.status_code}"


def test_invite_locked_seat(ctx):
    a, c, rid = ctx["a"], ctx["c"], ctx["rid"]
    assert a.post(f"{API}/rooms/{rid}/seat/8/lock").json()["locked"] is True
    r = a.post(f"{API}/rooms/{rid}/invite", json={"user_id": c.me["user_id"], "index": 8})
    a.post(f"{API}/rooms/{rid}/seat/8/lock")
    c.post(f"{API}/rooms/{rid}/invite/decline")
    assert r.status_code == 400, f"invite to locked seat allowed: {r.status_code}"
