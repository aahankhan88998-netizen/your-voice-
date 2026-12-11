# Iter16: Color Card Guess game - state, bet validation, settlement, idempotency, house safety
import time
import pytest
from tests.conftest import API, new_user, login, OWNER

ROUND, BET = 38, 30


def state(s):
    r = s.get(f"{API}/game/state")
    assert r.status_code == 200, r.text
    return r.json()


def wait_betting(s, min_left=12):
    for _ in range(80):
        d = state(s)
        if d["phase"] == "betting" and d["ends_in"] >= min_left:
            return d
        time.sleep(1)
    raise AssertionError("no betting window")


def wait_reveal(s, rn):
    for _ in range(60):
        d = state(s)
        if d["round_no"] == rn and d["phase"] == "reveal" and d["result"]:
            return d
        if d["round_no"] > rn:
            return d
        time.sleep(1)
    raise AssertionError("no reveal")


def coins(s):
    return state(s)["coins"]


# ---- state shape
def test_state_shape():
    u = new_user("g16s")
    d = state(u)
    assert d["phase"] in ("betting", "reveal")
    assert len(d["cards"]) == 8
    assert {c["id"]: c["mult"] for c in d["cards"]} == {"black": 5, "pink": 5, "blue": 5, "white": 10, "red": 10, "purple": 15, "orange": 25, "green": 45}
    assert list(d["amounts"]) == [50, 2000, 5000, 10000, 20000]
    assert d["max_cards"] == 4 and d["my_bets"] == {}
    assert d["coins"] == 5000 and d["win_balance"] == 0 and d["online"] >= 1
    assert isinstance(d["history"], list) and isinstance(d["winners"], list)
    assert 0 <= d["ends_in"] <= ROUND
    assert d["round_no"] == int(time.time() // ROUND) or abs(d["round_no"] - int(time.time() // ROUND)) <= 1


def test_state_requires_auth():
    import requests
    assert requests.get(f"{API}/game/state").status_code == 401


# ---- bet validation + deduction (single betting window)
def test_bet_validation_and_deduction():
    u = new_user("g16v")
    d = wait_betting(u, 15)
    rn = d["round_no"]
    r = u.post(f"{API}/game/bet", json={"cards": ["black"], "amount": 100})
    assert r.status_code == 400
    r = u.post(f"{API}/game/bet", json={"cards": ["gold"], "amount": 50})
    assert r.status_code == 400
    r = u.post(f"{API}/game/bet", json={"cards": [], "amount": 50})
    assert r.status_code in (400, 422)
    r = u.post(f"{API}/game/bet", json={"cards": ["black", "pink", "blue", "white", "red"], "amount": 50})
    assert r.status_code in (400, 422)
    r = u.post(f"{API}/game/bet", json={"cards": ["black", "pink", "blue"], "amount": 50})
    assert r.status_code == 200, r.text
    assert r.json()["coins"] == 5000 - 150
    r = u.post(f"{API}/game/bet", json={"cards": ["white", "red"], "amount": 50})
    assert r.status_code == 400 and "max 4" in r.json()["detail"].lower()
    # same card again is allowed (still 3 distinct), and 4th card OK
    r = u.post(f"{API}/game/bet", json={"cards": ["black", "white"], "amount": 50})
    assert r.status_code == 200, r.text
    assert r.json()["coins"] == 5000 - 250
    r = u.post(f"{API}/game/bet", json={"cards": ["green"], "amount": 20000})
    assert r.status_code == 400  # 5th distinct card
    r = u.post(f"{API}/game/bet", json={"cards": ["black"], "amount": 20000})
    assert r.status_code == 400 and "coins" in r.json()["detail"].lower()
    d2 = state(u)
    assert d2["round_no"] == rn
    assert d2["my_bets"] == {"black": 100, "pink": 50, "blue": 50, "white": 50}
    assert d2["coins"] == 4750


def test_bet_closed_during_reveal():
    u = new_user("g16c")
    for _ in range(60):
        d = state(u)
        if d["phase"] == "reveal" and d["ends_in"] > 2:
            break
        time.sleep(1)
    r = u.post(f"{API}/game/bet", json={"cards": ["black"], "amount": 50})
    assert r.status_code == 400 and "closed" in r.json()["detail"].lower()
    assert coins(u) == 5000


# ---- settlement: forced win for A (only safe card), idempotency, house safety
def stack(sess, plan):
    # plan: {card: n_bets_of_50}
    for card, n in plan.items():
        for _ in range(n):
            r = sess.post(f"{API}/game/bet", json={"cards": [card], "amount": 50})
            assert r.status_code == 200, r.text


def test_settlement_forced_win_and_idempotent():
    a, b, c = (new_user(f"g16w{i}") for i in range(3))
    d = wait_betting(a, 20)
    rn = d["round_no"]
    assert a.post(f"{API}/game/bet", json={"cards": ["black"], "amount": 50}).status_code == 200
    stack(b, {"pink": 9, "blue": 9, "white": 5, "red": 5})
    stack(c, {"purple": 3, "orange": 2, "green": 1})
    rv = wait_reveal(a, rn)
    assert rv["round_no"] == rn, "missed reveal window"
    # pool 1750 -> 90% 1575; only black (payout 250) is safe -> A must win
    assert rv["result"] == "black", rv
    assert rv["my_win"] == 250
    for _ in range(5):
        state(a)
    sa = state(a)
    assert sa["coins"] == 5000 - 50 + 250 and sa["win_balance"] == 250
    assert coins(b) == 5000 - 1400 and coins(c) == 5000 - 300
    assert state(b)["my_win"] == 0


def test_all_cards_unsafe_picks_min_payout_and_late_settle():
    # every card payout > 90% pool -> min payout card (black, first of ties); settled by later poll
    b, c = (new_user(f"g16u{i}") for i in range(2))
    d = wait_betting(b, 20)
    rn = d["round_no"]
    stack(b, {"black": 9, "pink": 9, "blue": 9, "white": 5})
    stack(c, {"red": 5, "purple": 3, "orange": 2, "green": 1})
    left = state(b)["ends_in"]
    time.sleep(max(0, left) + 9)  # no polling from us during reveal
    sb = state(b)
    assert sb["round_no"] > rn
    from pymongo import MongoClient
    import os
    from dotenv import load_dotenv
    load_dotenv("/app/backend/.env")
    db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
    rd = db.game_rounds.find_one({"round_no": rn})
    assert rd and rd["status"] == "settled" and rd["pool"] == 2150, rd
    assert rd["card"] == "black", rd
    assert sum(w["amount"] for w in rd["winners"]) == 2250
    assert sb["coins"] == 5000 - 1600 + 2250


def test_lone_player_never_wins_house_safety():
    # single user bets 4 cards: every bet card payout (>=5x) > 90% pool -> result always an un-bet card
    u = new_user("g16h")
    d = wait_betting(u, 12)
    rn = d["round_no"]
    assert u.post(f"{API}/game/bet", json={"cards": ["black", "pink", "blue", "white"], "amount": 50}).status_code == 200
    rv = wait_reveal(u, rn)
    if rv["round_no"] == rn:
        # other concurrent testers could add to the pool; normally result is unbet card
        assert rv["result"] in ("red", "purple", "orange", "green"), rv
        assert rv["my_win"] == 0
