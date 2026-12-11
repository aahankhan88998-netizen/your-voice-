# Iter38: Cover player APIs (get/gift/share/follow) + Colour game totals/hot/repeat/winners
import io, os, time, uuid, wave, struct, math
import pytest, requests
from pymongo import MongoClient

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"


def _env(k):
    for line in open("/app/backend/.env"):
        if line.startswith(k + "="):
            return line.split("=", 1)[1].strip().strip('"')


mdb = MongoClient(_env("MONGO_URL"))[_env("DB_NAME")]


def wav_bytes(sec=4):
    buf = io.BytesIO()
    w = wave.open(buf, "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
    w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 8))) for i in range(8000 * sec)))
    w.close()
    return buf.getvalue()


def register(tag):
    s = requests.Session()
    email = f"TEST_{tag}_{uuid.uuid4().hex[:6]}@test.com"
    r = s.post(f"{API}/auth/register", json={"email": email, "password": "Test@1234", "name": f"TEST_{tag}"})
    assert r.status_code == 200, r.text
    return s, r.json()


@pytest.fixture(scope="module")
def ctx():
    a, ua = register("A")
    b, ub = register("B")
    owner = requests.Session()
    assert owner.post(f"{API}/auth/login", json={"email": "owner@ktvroom.com", "password": "Owner@123"}).status_code == 200
    r = a.post(f"{API}/covers", data={"title": "TEST_cover iter38", "song_id": "sample_safar", "duration": "4"},
               files={"audio": ("t.wav", wav_bytes(), "audio/wav")})
    assert r.status_code == 200, r.text
    cid = r.json()["cover_id"]
    c = {"a": a, "b": b, "ua": ua, "ub": ub, "owner": owner, "cid": cid}
    yield c
    a.delete(f"{API}/covers/{cid}")
    b.post(f"{API}/users/{ua['user_id']}/follow") if mdb.follows.find_one({"follower_id": ub["user_id"], "following_id": ua["user_id"]}) else None
    print("TEST users left:", ua["user_id"], ub["user_id"])


# --- Cover detail
def test_get_cover_fields(ctx):
    r = ctx["b"].get(f"{API}/covers/{ctx['cid']}")
    assert r.status_code == 200
    d = r.json()
    for k in ("rank_label", "plays", "gifts", "is_following", "user", "song"):
        assert k in d, k
    assert d["is_following"] is False and isinstance(d["gifts"], list) and d["plays"] >= 1
    assert d["rank_label"].endswith(f"No. {d['rank']}")
    p1 = d["plays"]
    assert ctx["b"].get(f"{API}/covers/{ctx['cid']}").json()["plays"] == p1 + 1


def test_get_cover_404(ctx):
    assert ctx["b"].get(f"{API}/covers/nope_{uuid.uuid4().hex}").status_code == 404


# --- Gifting: insufficient coins rejected
def test_gift_new_user_insufficient(ctx):
    mdb.users.update_one({"user_id": ctx["ub"]["user_id"]}, {"$set": {"coins": 100}})  # test-created user
    r = ctx["b"].post(f"{API}/covers/{ctx['cid']}/gift", json={"gift_id": "p_bouquet", "count": 1})
    print("new user gift:", r.status_code, r.text[:100])
    assert r.status_code == 400


def test_gift_deducts_and_feed(ctx):
    mdb.users.update_one({"user_id": ctx["ub"]["user_id"]}, {"$set": {"coins": 2000}})  # test-created user top-up
    r = ctx["b"].post(f"{API}/covers/{ctx['cid']}/gift", json={"gift_id": "p_bouquet", "count": 1})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["coins"] == 2000 - 520 and d["gift"]["count"] == 1 and d["gift"]["gift"]["id"] == "p_bouquet"
    assert "return_pct" not in d["gift"]["gift"] and d["gift_coins"] == 520 and d["gifts_count"] == 1
    g = ctx["a"].get(f"{API}/covers/{ctx['cid']}").json()
    assert g["gift_coins"] == 520 and any(x["id"] == d["gift"]["id"] for x in g["gifts"])
    assert g["gifts"][-1]["from"]["user_id"] == ctx["ub"]["user_id"]


def test_gift_invalid(ctx):
    r = ctx["b"].post(f"{API}/covers/{ctx['cid']}/gift", json={"gift_id": "bogus_gift", "count": 1})
    assert r.status_code == 400
    r = ctx["b"].post(f"{API}/covers/{ctx['cid']}/gift", json={"gift_id": "p_bouquet", "count": 0})
    assert r.status_code == 422


def test_gift_lucky_rejected(ctx):
    lucky = requests.get(f"{API}/gifts/lucky").json() if requests.get(f"{API}/gifts/lucky").status_code == 200 else []
    if not lucky:
        pytest.skip("no lucky gifts configured")
    gid = lucky[0].get("id") or lucky[0].get("gift_id")
    assert ctx["b"].post(f"{API}/covers/{ctx['cid']}/gift", json={"gift_id": gid, "count": 1}).status_code == 400


def test_owner_gift_unlimited(ctx):
    r = ctx["owner"].post(f"{API}/covers/{ctx['cid']}/gift", json={"gift_id": "p_bouquet", "count": 2})
    assert r.status_code == 200 and r.json()["gift_coins"] == 520 * 3


def test_share_increments(ctx):
    s0 = ctx["b"].get(f"{API}/covers/{ctx['cid']}").json().get("shares", 0)
    r = ctx["b"].post(f"{API}/covers/{ctx['cid']}/share")
    assert r.status_code == 200 and r.json()["shares"] == s0 + 1
    assert ctx["b"].get(f"{API}/covers/{ctx['cid']}").json()["shares"] == s0 + 1
    assert ctx["b"].post(f"{API}/covers/nope/share").status_code == 404


def test_follow_reflects(ctx):
    r = ctx["b"].post(f"{API}/users/{ctx['ua']['user_id']}/follow")
    assert r.status_code == 200 and r.json()["is_following"] is True
    assert ctx["b"].get(f"{API}/covers/{ctx['cid']}").json()["is_following"] is True


def test_like_toggle(ctx):
    r = ctx["b"].post(f"{API}/covers/{ctx['cid']}/like").json()
    assert r["liked"] is True and r["likes"] == 1
    r = ctx["b"].post(f"{API}/covers/{ctx['cid']}/like").json()
    assert r["liked"] is False and r["likes"] == 0


# --- Colour game
def wait_betting(s, need=12):
    for _ in range(60):
        st = s.get(f"{API}/game/state").json()
        if st["phase"] == "betting" and st["ends_in"] > need:
            return st
        time.sleep(1)
    pytest.fail("no betting window")


def test_game_totals_repeat_winners(ctx):
    a, b = ctx["a"], ctx["b"]
    mdb.users.update_one({"user_id": ctx["ua"]["user_id"]}, {"$set": {"coins": 5000}})
    st = wait_betting(a)
    rn = st["round_no"]
    before = b.get(f"{API}/game/state").json()["card_totals"]
    assert a.post(f"{API}/game/bet", json={"cards": ["black", "pink"], "amount": 50}).status_code == 200
    assert a.post(f"{API}/game/bet", json={"cards": ["blue"], "amount": 100}).status_code == 200
    sb = b.get(f"{API}/game/state").json()
    assert sb["round_no"] == rn
    tot = sb["card_totals"]
    for card, amt in (("black", 50), ("pink", 50), ("blue", 100)):
        assert tot[card]["coins"] - before.get(card, {}).get("coins", 0) == amt
        assert tot[card]["players"] >= 1
    assert sb["my_bets"] == {}
    # repeat in same round with no prior round -> 400
    r = a.post(f"{API}/game/repeat")
    assert r.status_code == 400
    # next round
    for _ in range(60):
        st2 = a.get(f"{API}/game/state").json()
        if st2["round_no"] > rn and st2["phase"] == "betting" and st2["ends_in"] > 5:
            break
        time.sleep(1)
    assert st2["last_bets"] == {"black": 50, "pink": 50, "blue": 100}
    coins0 = st2["coins"]
    r = a.post(f"{API}/game/repeat")
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 200 and r.json()["coins"] == coins0 - 200
    st3 = a.get(f"{API}/game/state").json()
    assert st3["my_bets"] == {"black": 50, "pink": 50, "blue": 100}
    # winners deduped + sorted
    ids = [w["user"]["user_id"] for w in st3["winners"]]
    assert len(ids) == len(set(ids))
    amts = [w["amount"] for w in st3["winners"]]
    assert amts == sorted(amts, reverse=True)
    print("winners:", len(ids), "round", st3["round_no"])


def test_repeat_twice_exceeds_or_doubles(ctx):
    # informational: second repeat in same round
    a = ctx["a"]
    st = a.get(f"{API}/game/state").json()
    if st["phase"] != "betting":
        pytest.skip("not betting")
    r = a.post(f"{API}/game/repeat")
    print("second repeat:", r.status_code, r.text[:120], a.get(f"{API}/game/state").json()["my_bets"])
