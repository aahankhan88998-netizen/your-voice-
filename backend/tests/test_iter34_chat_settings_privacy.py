# Iteration 34: Chat Details (chat-settings, block, clear, search, report, translate), Privacy/Settings, Treasure loot guard
import os
import time
import uuid
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
OWNER = ("owner@ktvroom.com", "Owner@123")
HOMEB = ("homeb@test.com", "Test@123")
ROOM = "bae6e3b35177463ab0cc32fa606303ee"


def login(email, pw):
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": email, "password": pw})
    if r.status_code != 200:
        pytest.skip(f"login failed {email}: {r.status_code}")
    s.uid = r.json()["user_id"]
    return s


@pytest.fixture(scope="module")
def owner():
    s = login(*OWNER)
    yield s
    # reset everything we may have changed on owner
    s.put(f"{API}/me/privacy", json={"stealth": False, "online_status": True, "hide_wealth": False, "hide_noble": False,
                                      "private_message": "everyone", "accept_calls": True, "show_follows": True, "notif_off": []})


@pytest.fixture(scope="module")
def homeb():
    s = login(*HOMEB)
    yield s
    s.put(f"{API}/me/privacy", json={"show_follows": True, "private_message": "everyone", "notif_off": []})


@pytest.fixture(scope="module")
def tuser():
    email = f"TEST_it34_{uuid.uuid4().hex[:6]}@test.com"
    s = requests.Session()
    r = s.post(f"{API}/auth/register", json={"email": email, "password": "Test@1234", "name": "TEST_it34"})
    assert r.status_code == 200, r.text
    s.uid = r.json()["user_id"]
    s.email = email
    return s


# ---- chat settings persistence ----
class TestChatSettings:
    def test_get_default_and_put_persist(self, owner, homeb):
        r = owner.get(f"{API}/chat-settings/{homeb.uid}")
        assert r.status_code == 200
        d = r.json()
        assert d["user"]["user_id"] == homeb.uid
        for k in ("pinned", "muted", "blocked", "block_calls", "remark", "bg", "auto_translate", "translate_lang"):
            assert k in d
        r = owner.put(f"{API}/chat-settings/{homeb.uid}", json={"pinned": True, "muted": True, "block_calls": True, "remark": "  TEST_Remark  ",
                                                                  "bg": "night", "auto_translate": True, "translate_lang": "Hindi"})
        assert r.status_code == 200
        g = owner.get(f"{API}/chat-settings/{homeb.uid}").json()
        assert g["pinned"] and g["muted"] and g["block_calls"] and g["auto_translate"]
        assert g["remark"] == "TEST_Remark" and g["bg"] == "night" and g["translate_lang"] == "Hindi"
        r = owner.put(f"{API}/chat-settings/{homeb.uid}", json={"pinned": False, "muted": False, "block_calls": False, "remark": "", "bg": "",
                                                                  "auto_translate": False, "translate_lang": "English"})
        g = owner.get(f"{API}/chat-settings/{homeb.uid}").json()
        assert not g["pinned"] and not g["muted"] and g["remark"] == ""

    def test_get_unknown_user_404(self, owner):
        assert owner.get(f"{API}/chat-settings/user_nonexistent_x").status_code == 404


# ---- block ----
class TestBlock:
    def test_block_flow(self, owner, homeb):
        owner.put(f"{API}/chat-settings/{homeb.uid}", json={"blocked": True})
        try:
            r = homeb.post(f"{API}/dm/{owner.uid}", json={"text": "TEST_blocked msg"})
            assert r.status_code == 403, r.text
            r = owner.post(f"{API}/dm/{homeb.uid}", json={"text": "TEST_from blocker"})
            assert r.status_code == 400
            bl = owner.get(f"{API}/me/blocked").json()
            assert any(u["user_id"] == homeb.uid for u in bl)
            th = homeb.get(f"{API}/dm/{owner.uid}").json()
            assert th["blocked_me"] is True
        finally:
            owner.put(f"{API}/chat-settings/{homeb.uid}", json={"blocked": False})
        assert homeb.post(f"{API}/dm/{owner.uid}", json={"text": "TEST_after unblock"}).status_code == 200


# ---- private message privacy ----
class TestPrivateMessage:
    def test_nobody_blocks_dm(self, owner, homeb, tuser):
        r = homeb.put(f"{API}/me/privacy", json={"private_message": "nobody"})
        assert r.status_code == 200 and r.json()["private_message"] == "nobody"
        try:
            assert tuser.post(f"{API}/dm/{homeb.uid}", json={"text": "hi"}).status_code == 403
        finally:
            homeb.put(f"{API}/me/privacy", json={"private_message": "everyone"})
        assert tuser.post(f"{API}/dm/{homeb.uid}", json={"text": "TEST_hi homeb"}).status_code == 200

    def test_invalid_option(self, homeb):
        assert homeb.put(f"{API}/me/privacy", json={"private_message": "bogus"}).status_code == 400


# ---- VIP-only privacy ----
class TestPrivacyVip:
    def test_nonvip_rejected(self, homeb):
        for k in ("stealth", "hide_wealth", "hide_noble"):
            r = homeb.put(f"{API}/me/privacy", json={k: True})
            assert r.status_code == 403, k
        assert homeb.get(f"{API}/me/privacy").json()["stealth"] is False

    def test_owner_allowed_and_hide_wealth(self, owner, homeb):
        r = owner.put(f"{API}/me/privacy", json={"hide_wealth": True, "hide_noble": True})
        assert r.status_code == 200 and r.json()["is_vip"] is True
        u = homeb.get(f"{API}/users/{owner.uid}").json()
        assert u.get("wealth_level", 0) == 0 and u.get("vip_badge", "") == ""
        owner.put(f"{API}/me/privacy", json={"hide_wealth": False, "hide_noble": False})

    def test_stealth_room_online(self, owner, homeb):
        owner.put(f"{API}/me/privacy", json={"stealth": True})
        try:
            assert owner.post(f"{API}/rooms/{ROOM}/enter", json={}).status_code == 200
            assert homeb.post(f"{API}/rooms/{ROOM}/enter", json={}).status_code == 200
            owner.get(f"{API}/rooms/{ROOM}/state")
            st = homeb.get(f"{API}/rooms/{ROOM}/state").json()
            ids = [u["user_id"] for u in st["online_users"]]
            assert owner.uid not in ids
            assert homeb.uid in ids
            own = owner.get(f"{API}/rooms/{ROOM}/state").json()
            assert owner.uid in [u["user_id"] for u in own["online_users"]]
        finally:
            owner.put(f"{API}/me/privacy", json={"stealth": False})
        st = homeb.get(f"{API}/rooms/{ROOM}/state").json()
        assert owner.uid in [u["user_id"] for u in st["online_users"]]

    def test_stealth_profile_visit(self, owner, tuser):
        owner.put(f"{API}/me/privacy", json={"stealth": True})
        try:
            owner.get(f"{API}/users/{tuser.uid}")
            assert tuser.get(f"{API}/users/{tuser.uid}").json()["visitors"] == 0
        finally:
            owner.put(f"{API}/me/privacy", json={"stealth": False})
        owner.get(f"{API}/users/{tuser.uid}")
        assert tuser.get(f"{API}/users/{tuser.uid}").json()["visitors"] == 1


# ---- show_follows ----
class TestShowFollows:
    def test_hide_follows(self, owner, homeb):
        homeb.put(f"{API}/me/privacy", json={"show_follows": False})
        try:
            u = owner.get(f"{API}/users/{homeb.uid}").json()
            assert u["followers"] is None and u["following"] is None
            me = homeb.get(f"{API}/users/{homeb.uid}").json()
            assert isinstance(me["followers"], int)
        finally:
            homeb.put(f"{API}/me/privacy", json={"show_follows": True})
        assert isinstance(owner.get(f"{API}/users/{homeb.uid}").json()["followers"], int)


# ---- notif_off ----
class TestNotifOff:
    def test_follow_notification_suppressed(self, tuser, homeb):
        r = tuser.put(f"{API}/me/privacy", json={"notif_off": ["follow"]})
        assert r.status_code == 200 and r.json()["notif_off"] == ["follow"]
        r = homeb.post(f"{API}/users/{tuser.uid}/follow")
        assert r.status_code == 200
        notes = tuser.get(f"{API}/notifications").json()
        items = notes if isinstance(notes, list) else notes.get("items", notes.get("notifications", []))
        assert not any(n.get("type") == "follow" for n in items), items
        homeb.post(f"{API}/users/{tuser.uid}/follow")  # unfollow


# ---- password ----
class TestPassword:
    def test_password_rules(self, tuser):
        assert tuser.post(f"{API}/auth/password", json={"current": "Test@1234", "new": "abc"}).status_code == 400
        assert tuser.post(f"{API}/auth/password", json={"current": "wrong", "new": "NewPass@1"}).status_code == 400
        assert tuser.post(f"{API}/auth/password", json={"new": "NewPass@1"}).status_code == 400
        r = tuser.post(f"{API}/auth/password", json={"current": "Test@1234", "new": "NewPass@1"})
        assert r.status_code == 200 and r.json()["ok"]
        assert requests.post(f"{API}/auth/login", json={"email": tuser.email, "password": "NewPass@1"}).status_code == 200
        assert requests.post(f"{API}/auth/login", json={"email": tuser.email, "password": "Test@1234"}).status_code == 401


# ---- feedback / reports ----
class TestFeedbackReports:
    def test_feedback(self, tuser):
        assert tuser.post(f"{API}/feedback", json={"text": "  "}).status_code == 400
        assert tuser.post(f"{API}/feedback", json={"text": "TEST_feedback it34"}).json()["ok"]

    def test_report(self, tuser, homeb):
        r = tuser.post(f"{API}/reports", json={"target_id": homeb.uid, "reason": "Spam", "detail": "TEST_it34"})
        assert r.status_code == 200 and r.json()["ok"]


# ---- search / clear / inbox ----
class TestSearchClearInbox:
    def test_search_clear_inbox(self, tuser, homeb):
        tag = f"TESTsearch{uuid.uuid4().hex[:5]}"
        assert tuser.post(f"{API}/dm/{homeb.uid}", json={"text": f"hello {tag}"}).status_code == 200
        res = homeb.get(f"{API}/dm/{tuser.uid}/search", params={"q": tag}).json()
        assert len(res) == 1 and tag in res[0]["text"]
        # pin + mute
        homeb.put(f"{API}/chat-settings/{tuser.uid}", json={"pinned": True, "muted": True, "remark": "TEST_R"})
        inbox = homeb.get(f"{API}/inbox").json()
        assert inbox[0]["user"]["user_id"] == tuser.uid
        assert inbox[0]["pinned"] and inbox[0]["unread"] == 0 and inbox[0]["muted"] and inbox[0]["remark"] == "TEST_R"
        homeb.put(f"{API}/chat-settings/{tuser.uid}", json={"pinned": False, "muted": False, "remark": ""})
        # clear
        time.sleep(0.2)
        assert homeb.post(f"{API}/chat-settings/{tuser.uid}/clear").json()["ok"]
        assert homeb.get(f"{API}/dm/{tuser.uid}").json()["messages"] == []
        assert not any(c["user"]["user_id"] == tuser.uid for c in homeb.get(f"{API}/inbox").json())
        assert homeb.get(f"{API}/dm/{tuser.uid}/search", params={"q": tag}).json() == []
        assert len(tuser.get(f"{API}/dm/{homeb.uid}").json()["messages"]) >= 1  # other side unaffected
        time.sleep(0.2)
        tuser.post(f"{API}/dm/{homeb.uid}", json={"text": "TEST_new after clear"})
        assert any(c["user"]["user_id"] == tuser.uid for c in homeb.get(f"{API}/inbox").json())
        assert len(homeb.get(f"{API}/dm/{tuser.uid}").json()["messages"]) == 1


# ---- translate (real LLM) ----
class TestTranslate:
    def test_translate(self, tuser):
        r = tuser.post(f"{API}/translate", json={"text": f"Hola amigo, ¿cómo estás hoy? {uuid.uuid4().hex[:3]}", "lang": "English"}, timeout=60)
        assert r.status_code == 200, r.text
        out = r.json()["text"].lower()
        assert out and ("friend" in out or "how are you" in out), out

    def test_translate_empty(self, tuser):
        assert tuser.post(f"{API}/translate", json={"text": "  "}).status_code == 400


# ---- treasure loot guard ----
class TestTreasureGuard:
    def test_status_and_loot_requires_presence(self, tuser):
        st = tuser.get(f"{API}/rooms/{ROOM}/treasure").json()
        assert "next_in" in st and "target" in st
        box = (st.get("active") or st.get("last") or {}).get("box_id", "x")
        r = tuser.post(f"{API}/rooms/{ROOM}/treasure/{box}/loot")
        assert r.status_code == 403
