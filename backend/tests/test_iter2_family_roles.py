# Iteration 2: families (create/join/approve/co-captain/leave), room role actions, DM room invite, my-room, ws/user
import json
import asyncio
import pytest
import websockets
from conftest import API, BASE_URL, new_user, new_room, track, login, OWNER


@pytest.fixture(scope="module")
def fam():
    o, j, k = new_user("famOwner"), new_user("famJoin"), new_user("famK")
    r = o.post(f"{API}/families", json={"name": "TEST_family", "slogan": "TEST slogan"})
    assert r.status_code == 200, r.text
    f = r.json()
    track("family", f["family_id"])
    return {"o": o, "j": j, "k": k, "fid": f["family_id"], "f": f}


# --- families ---
def test_family_create_view(fam):
    f = fam["f"]
    assert f["name"] == "TEST_family" and f["my_role"] == "owner" and f["count"] == 1
    mine = fam["o"].get(f"{API}/families/mine").json()
    assert mine["family_id"] == fam["fid"]


def test_family_create_twice_rejected(fam):
    assert fam["o"].post(f"{API}/families", json={"name": "TEST_dup"}).status_code == 400


def test_family_join_approve_cocaptain_flow(fam):
    o, j, k, fid = fam["o"], fam["j"], fam["k"], fam["fid"]
    assert j.post(f"{API}/families/{fid}/join").status_code == 200
    v = j.get(f"{API}/families/{fid}").json()
    assert v["requested"] is True and v["requests"] == []  # non-staff can't see requests
    v = o.get(f"{API}/families/{fid}").json()
    assert any(u["user_id"] == j.me["user_id"] for u in v["requests"])
    # non-owner cannot approve
    assert k.post(f"{API}/families/{fid}/requests/{j.me['user_id']}/approve").status_code == 403
    v = o.post(f"{API}/families/{fid}/requests/{j.me['user_id']}/approve").json()
    assert any(u["user_id"] == j.me["user_id"] for u in v["members"]) and v["count"] == 2
    # make co-captain
    v = o.post(f"{API}/families/{fid}/cocaptain/{j.me['user_id']}").json()
    assert j.me["user_id"] in v["co_captains"]
    # co-captain can approve k's request
    assert k.post(f"{API}/families/{fid}/join").status_code == 200
    r = j.post(f"{API}/families/{fid}/requests/{k.me['user_id']}/approve")
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 3
    # co-captain cannot set co-captain
    assert j.post(f"{API}/families/{fid}/cocaptain/{k.me['user_id']}").status_code == 403
    # remove co-captain
    v = o.post(f"{API}/families/{fid}/cocaptain/{j.me['user_id']}").json()
    assert j.me["user_id"] not in v["co_captains"]


def test_family_reject_and_leave(fam):
    o, k, fid = fam["o"], fam["k"], fam["fid"]
    assert o.post(f"{API}/families/{fid}/leave").status_code == 400  # owner can't leave
    assert k.post(f"{API}/families/{fid}/leave").status_code == 200
    assert k.get(f"{API}/families/mine").json() == {}
    k.post(f"{API}/families/{fid}/join")
    v = o.post(f"{API}/families/{fid}/requests/{k.me['user_id']}/reject").json()
    assert all(u["user_id"] != k.me["user_id"] for u in v["requests"] + v["members"])


def test_family_list_contains(fam):
    lst = fam["k"].get(f"{API}/families").json()
    assert any(f["family_id"] == fam["fid"] for f in lst)


# --- room roles ---
@pytest.fixture(scope="module")
def room():
    a, b, c = new_user("rOwner"), new_user("rAdmin"), new_user("rUser")
    rid = new_room(a, "chat", "TEST_roles_room")
    for s in (a, b, c):
        s.post(f"{API}/rooms/{rid}/enter", json={})
    return {"a": a, "b": b, "c": c, "rid": rid}


def test_owner_makes_admin_and_admin_powers(room):
    a, b, c, rid = room["a"], room["b"], room["c"], room["rid"]
    bid, cid = b.me["user_id"], c.me["user_id"]
    assert c.post(f"{API}/rooms/{rid}/users/{bid}/mute").status_code == 403
    assert a.post(f"{API}/rooms/{rid}/users/{bid}/admin").status_code == 200
    st = b.get(f"{API}/rooms/{rid}/state").json()
    assert st["room_role"] == "admin" and st["is_staff"] is True
    # admin can't manage admins, can mute user
    assert b.post(f"{API}/rooms/{rid}/users/{cid}/admin").status_code == 403
    assert b.post(f"{API}/rooms/{rid}/users/{cid}/mute").status_code == 200
    assert cid in a.get(f"{API}/rooms/{rid}/state").json()["muted_ids"]
    assert b.post(f"{API}/rooms/{rid}/users/{cid}/unmute").status_code == 200
    # admin can't act on owner
    assert b.post(f"{API}/rooms/{rid}/users/{a.me['user_id']}/block").status_code == 400
    # admin blocks user, user cannot enter
    assert b.post(f"{API}/rooms/{rid}/users/{cid}/block").status_code == 200
    assert c.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 403
    st = a.get(f"{API}/rooms/{rid}/state").json()
    assert any(u["user_id"] == cid for u in st["blocked_users"])
    assert b.post(f"{API}/rooms/{rid}/users/{cid}/unblock").status_code == 200
    assert c.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    assert a.post(f"{API}/rooms/{rid}/users/{bid}/unadmin").status_code == 200
    assert b.get(f"{API}/rooms/{rid}/state").json()["room_role"] is None


def test_invite_user_not_in_room(room):
    """Inviting a user who never entered the room should be rejected (or at least they shouldn't be seated)."""
    a, rid = room["a"], room["rid"]
    outsider = new_user("outsider")
    r = a.post(f"{API}/rooms/{rid}/invite", json={"user_id": outsider.me["user_id"], "index": 4})
    r2 = outsider.post(f"{API}/rooms/{rid}/invite/accept")
    seats = a.get(f"{API}/rooms/{rid}/state").json()["seats"]
    seated = seats[4]["user_id"] == outsider.me["user_id"]
    if seated:
        a.post(f"{API}/rooms/{rid}/seat/4/kick")
    assert not (r.status_code == 200 and r2.status_code == 200), f"outsider invite {r.status_code}, accept {r2.status_code}, seated={seated}"


# --- DM room invite + my room ---
def test_dm_room_invite_and_inbox(room):
    a, c, rid = room["a"], room["c"], room["rid"]
    text = f"[[room:{rid}|TEST_roles_room]]"
    r = a.post(f"{API}/dm/{c.me['user_id']}", json={"text": text})
    assert r.status_code == 200
    inbox = c.get(f"{API}/inbox").json()
    conv = next(x for x in inbox if x["user"]["user_id"] == a.me["user_id"])
    assert conv["last_text"] == "🎤 Room invite"
    msgs = c.get(f"{API}/dm/{a.me['user_id']}").json()["messages"]
    assert msgs[-1]["text"] == text


def test_rooms_mine_and_one_per_owner(room):
    a, rid = room["a"], room["rid"]
    assert a.get(f"{API}/rooms/mine").json()["room_id"] == rid
    lst = a.get(f"{API}/rooms").json()
    owners = [(x["owner"] or {}).get("user_id") for x in lst]
    assert len(owners) == len(set(owners))


# --- 1:1 call signaling ---
def test_ws_user_call_relay(room):
    a, c = room["a"], room["c"]
    wsurl = BASE_URL.replace("https://", "wss://").replace("http://", "ws://") + "/api/ws/user"

    def ck(s):
        return "; ".join(f"{k}={v}" for k, v in s.cookies.get_dict().items())

    async def run():
        async with websockets.connect(wsurl, additional_headers={"Cookie": ck(a)}) as wa, \
                websockets.connect(wsurl, additional_headers={"Cookie": ck(c)}) as wc:
            await asyncio.sleep(0.5)
            await wa.send(json.dumps({"type": "call", "to": c.me["user_id"], "data": {"kind": "ring"}}))
            m = json.loads(await asyncio.wait_for(wc.recv(), 5))
            assert m["type"] == "call" and m["from"] == a.me["user_id"] and m["data"]["kind"] == "ring"
            assert m["from_user"]["user_id"] == a.me["user_id"]
            await wa.send(json.dumps({"type": "call", "to": "nonexistent", "data": {"kind": "ring"}}))
            m = json.loads(await asyncio.wait_for(wa.recv(), 5))
            assert m["data"]["kind"] == "offline"
    asyncio.run(run())
