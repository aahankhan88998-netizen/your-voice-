# Iter17: Color Card game - new amounts, bet validation, weighted settlement (solo players CAN win)
import time
import requests
from tests.conftest import API, new_user

ROUND, BET = 38, 30
AMOUNTS = [50, 100, 500, 1000, 2000, 5000, 10000, 20000]
MULT = {"black": 5, "pink": 5, "blue": 5, "white": 10, "red": 10, "purple": 15, "orange": 25, "green": 45}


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


# ---- state shape
def test_state_shape():
    u = new_user("g17s")
    d = state(u)
    assert d["phase"] in ("betting", "reveal")
    assert {c["id"]: c["mult"] for c in d["cards"]} == MULT
    assert list(d["amounts"]) == AMOUNTS
    assert d["max_cards"] == 4 and d["my_bets"] == {}
    assert isinstance(d["coins"], int) and d["win_balance"] == 0
    assert isinstance(d["history"], list) and isinstance(d["winners"], list)
    assert 0 <= d["ends_in"] <= ROUND


def test_state_requires_auth():
    assert requests.get(f"{API}/game/state").status_code == 401


# ---- bet validation + deduction
def test_bet_validation_and_deduction():
    u = new_user("g17v")
    d = wait_betting(u, 15)
    c0 = d["coins"]
    rn = d["round_no"]
    assert u.post(f"{API}/game/bet", json={"cards": ["black"], "amount": 75}).status_code == 400
    assert u.post(f"{API}/game/bet", json={"cards": ["gold"], "amount": 50}).status_code == 400
    assert u.post(f"{API}/game/bet", json={"cards": [], "amount": 50}).status_code in (400, 422)
    assert u.post(f"{API}/game/bet", json={"cards": list(MULT)[:5], "amount": 50}).status_code in (400, 422)
    r = u.post(f"{API}/game/bet", json={"cards": ["black", "pink", "blue"], "amount": 50})
    assert r.status_code == 200, r.text
    assert r.json()["coins"] == c0 - 150
    r = u.post(f"{API}/game/bet", json={"cards": ["white", "red"], "amount": 50})
    assert r.status_code == 400 and "max 4" in r.json()["detail"].lower()
    r = u.post(f"{API}/game/bet", json={"cards": ["black", "white"], "amount": 100})
    assert r.status_code == 200, r.text
    assert r.json()["coins"] == c0 - 350
    r = u.post(f"{API}/game/bet", json={"cards": ["black"], "amount": 20000})
    assert r.status_code == 400 and "coins" in r.json()["detail"].lower()
    d2 = state(u)
    assert d2["round_no"] == rn
    assert d2["my_bets"] == {"black": 150, "pink": 50, "blue": 50, "white": 100}
    assert d2["coins"] == c0 - 350


def test_bet_closed_during_reveal():
    u = new_user("g17c")
    c0 = state(u)["coins"]
    for _ in range(60):
        d = state(u)
        if d["phase"] == "reveal" and d["ends_in"] > 2:
            break
        time.sleep(1)
    r = u.post(f"{API}/game/bet", json={"cards": ["black"], "amount": 50})
    assert r.status_code == 400 and "closed" in r.json()["detail"].lower()
    assert state(u)["coins"] == c0


# ---- solo player can win: up to 6 rounds, fresh user each round betting 50 on 4 cards
def test_solo_player_can_win():
    results = []
    for i in range(6):
        u = new_user(f"g17solo{i}")
        d = wait_betting(u, 10)
        rn, c0 = d["round_no"], d["coins"]
        cards = ["black", "pink", "blue", "white"]
        r = u.post(f"{API}/game/bet", json={"cards": cards, "amount": 50})
        assert r.status_code == 200, r.text
        rv = wait_reveal(u, rn)
        if rv["round_no"] != rn:
            continue
        res = rv["result"]
        exp = 50 * MULT[res] if res in cards else 0
        assert rv["my_win"] == exp, rv
        time.sleep(1)
        s = state(u)
        assert s["coins"] == c0 - 200 + exp, (s["coins"], c0, exp)
        assert s["win_balance"] == exp
        results.append((rn, res, exp))
        print("ROUND", rn, res, exp)
        if sum(1 for x in results if x[2] > 0) >= 2:
            break
    print("RESULTS", results)
    assert any(x[2] > 0 for x in results), f"solo player never won: {results}"
