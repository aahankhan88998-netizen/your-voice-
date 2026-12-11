# Iteration 11: diamond wallet, gift->diamonds, exchange, owner tags, premium/3D gifts
import requests
import pytest
from conftest import API, BASE_URL, new_user, new_room, login, OWNER


@pytest.fixture(scope="module")
def ctx(owner):
    a = new_user("gA")
    b = new_user("gB")
    rid = new_room(owner, name="TEST_diamond_room")
    for s in (owner, a, b):
        assert s.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    return {"a": a, "b": b, "rid": rid}


# gifts catalogue
def test_gifts_catalogue():
    r = requests.get(f"{API}/gifts")
    assert r.status_code == 200
    g = r.json()
    assert len(g) == 34, len(g)  # iter13: old 8 demo gifts removed
    prem = [x for x in g if x["id"].startswith("p_")]
    assert len(prem) == 25
    prices = sorted(x["price"] for x in prem)
    assert prices[0] >= 500 and prices[-1] <= 10000
    assert all(x["image"].startswith("/gifts3d/") for x in prem)
    fx = {x["id"] for x in g if x.get("fx") == "3d"}
    assert fx == {"fx_castle", "fx_yacht", "fx_carriage", "fx_dragon", "fx_phoenix", "fx_couple", "fx_balloon", "fx_rings", "fx_fireworks"}


def test_gift_images_served():
    g = requests.get(f"{API}/gifts").json()
    bad = []
    for x in g:
        if x.get("image", "").startswith("/gifts3d"):
            r = requests.get(BASE_URL + x["image"])
            if r.status_code != 200 or "image" not in r.headers.get("content-type", ""):
                bad.append((x["image"], r.status_code, r.headers.get("content-type")))
    assert not bad, bad


# wallet basics
def test_wallet_get_new_user(ctx):
    r = ctx["b"].get(f"{API}/wallet")
    assert r.status_code == 200
    d = r.json()
    assert d["diamonds"] == 0
    assert d["rate"] == {"diamonds": 100, "coins": 35}
    assert [o["diamonds"] for o in d["options"]] == [100, 600, 2000, 4000, 10000]
    assert [o["coins"] for o in d["options"]] == [35, 210, 700, 1400, 3500]


def test_wallet_unauth():
    assert requests.get(f"{API}/wallet").status_code == 401


def test_exchange_below_min(ctx):
    assert ctx["b"].post(f"{API}/wallet/exchange", json={"diamonds": 99}).status_code == 422


def test_exchange_insufficient(ctx):
    r = ctx["b"].post(f"{API}/wallet/exchange", json={"diamonds": 100})
    assert r.status_code == 400
    assert "Not enough diamonds" in r.text


# gifting -> diamonds
def test_user_gift_gives_diamonds(ctx):
    a, b, rid = ctx["a"], ctx["b"], ctx["rid"]
    coins_before = a.get(f"{API}/wallet").json()["coins"]
    r = a.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": "p_" + "x", "count": 1})
    assert r.status_code == 400  # invalid gift
    gifts = requests.get(f"{API}/gifts").json()
    cheap = min((x for x in gifts if x["id"].startswith("p_")), key=lambda x: x["price"])
    r = a.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": cheap["id"], "count": 2})
    assert r.status_code == 200, r.text
    assert a.get(f"{API}/wallet").json()["coins"] == coins_before - cheap["price"] * 2
    w = b.get(f"{API}/wallet").json()
    assert w["diamonds"] == cheap["price"] * 2
    me = b.get(f"{API}/auth/me").json()
    assert me["diamonds"] == cheap["price"] * 2
    h = b.get(f"{API}/wallet/history").json()
    assert h[0]["kind"] == "gift_in" and h[0]["diamonds"] == cheap["price"] * 2
    ctx["expected"] = cheap["price"] * 2


def test_user_gift_insufficient_coins(ctx):
    a, b, rid = ctx["a"], ctx["b"], ctx["rid"]
    r = a.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": "fx_phoenix", "count": 1})
    assert r.status_code == 400 and "Not enough coins" in r.text


def test_owner_3d_gift_and_exchange(owner, ctx):
    b, rid = ctx["b"], ctx["rid"]
    r = owner.post(f"{API}/rooms/{rid}/gift", json={"to_user_id": b.me["user_id"], "gift_id": "fx_phoenix", "count": 1})
    assert r.status_code == 200, r.text
    exp = ctx["expected"] + 1000000  # fx_phoenix repriced in iter12
    w = b.get(f"{API}/wallet").json()
    assert w["diamonds"] == exp
    coins0 = w["coins"]
    r = b.post(f"{API}/wallet/exchange", json={"diamonds": 2000})
    assert r.status_code == 200
    d = r.json()
    assert d["got"] == 700 and d["diamonds"] == exp - 2000 and d["coins"] == coins0 + 700
    # custom odd amount: floor
    r = b.post(f"{API}/wallet/exchange", json={"diamonds": 155})
    assert r.json()["got"] == 54
    w2 = b.get(f"{API}/wallet").json()
    assert w2["diamonds"] == exp - 2155 and w2["coins"] == coins0 + 754
    h = b.get(f"{API}/wallet/history").json()
    assert h[0]["kind"] == "exchange" and h[0]["diamonds"] == -155 and h[0]["coins"] == 54
    # room messages contain fx gift
    msgs = owner.get(f"{API}/rooms/{rid}").json()
    ctx["room_state"] = msgs


# tags
def test_tag_non_owner_forbidden(ctx):
    r = ctx["a"].post(f"{API}/admin/users/{ctx['b'].me['user_id']}/tag", json={"tag": "best_singer", "value": True})
    assert r.status_code == 403


def test_tag_invalid(owner, ctx):
    r = owner.post(f"{API}/admin/users/{ctx['b'].me['user_id']}/tag", json={"tag": "foo", "value": True})
    assert r.status_code == 400


def test_tags_flow(owner, ctx):
    uid = ctx["b"].me["user_id"]
    for t in ("best_singer", "track_uploader", "official_admin"):
        r = owner.post(f"{API}/admin/users/{uid}/tag", json={"tag": t, "value": True})
        assert r.status_code == 200, r.text
    assert set(r.json()["tags"]) == {"best_singer", "track_uploader", "official_admin"}
    me = ctx["b"].get(f"{API}/auth/me").json()
    assert me["role"] == "admin"
    assert set(me["tags"]) == {"best_singer", "track_uploader", "official_admin"}
    pub = requests.get(f"{API}/users/{uid}", cookies=owner.cookies)
    if pub.status_code == 200:
        body = pub.json()
        u = body.get("user", body)
        assert set(u["tags"]) == {"best_singer", "track_uploader", "official_admin"}
    # remove
    for t in ("official_admin", "track_uploader"):
        assert owner.post(f"{API}/admin/users/{uid}/tag", json={"tag": t, "value": False}).status_code == 200
    me = ctx["b"].get(f"{API}/auth/me").json()
    assert me["role"] == "user" and me["tags"] == ["best_singer"]
