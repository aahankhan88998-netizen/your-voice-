# Couple (CP) system API regression tests - iteration 10
import requests
from conftest import API, new_user


def post(s, path):
    return s.post(f"{API}{path}")


class TestCouple:
    def test_full_flow_and_rules(self):
        a, b, c = new_user("cpa"), new_user("cpb"), new_user("cpc")
        aid, bid, cid = a.me["user_id"], b.me["user_id"], c.me["user_id"]
        # self request
        assert post(a, f"/cp/request/{aid}").status_code == 400
        # unknown user
        assert post(a, "/cp/request/user_nonexist").status_code == 404
        # unauth
        assert requests.post(f"{API}/cp/request/{bid}").status_code == 401
        r = post(a, f"/cp/request/{bid}")
        assert r.status_code == 200, r.text
        req = r.json()
        assert req["from_id"] == aid and req["to_id"] == bid and req["status"] == "pending"
        # duplicate (both directions)
        assert post(a, f"/cp/request/{bid}").status_code == 400
        assert post(b, f"/cp/request/{aid}").status_code == 400
        # another pending: c -> a, a -> c? c->b
        r2 = post(c, f"/cp/request/{bid}").json()
        # receiver view
        me_b = b.get(f"{API}/cp/me").json()
        assert {x["id"] for x in me_b["incoming"]} == {req["id"], r2["id"]}
        assert me_b["incoming"][0]["user"]["user_id"] in (aid, cid)
        me_a = a.get(f"{API}/cp/me").json()
        assert me_a["outgoing"][0]["id"] == req["id"] and me_a["outgoing"][0]["user"]["user_id"] == bid
        # cp/user pending
        pu = a.get(f"{API}/cp/user/{bid}").json()
        assert pu["pending"]["id"] == req["id"] and pu["partner"] is None
        # notification
        notes = b.get(f"{API}/notifications").json()
        items = notes if isinstance(notes, list) else notes.get("items", notes.get("notifications", []))
        assert any(n.get("type") == "cp" and n.get("ref") == req["id"] for n in items), notes
        # permissions
        assert post(a, f"/cp/{req['id']}/accept").status_code == 403
        assert post(a, f"/cp/{req['id']}/reject").status_code == 403
        assert post(b, f"/cp/{req['id']}/cancel").status_code == 403
        assert post(c, f"/cp/{req['id']}/accept").status_code == 403
        assert post(b, f"/cp/{req['id']}/bogus").status_code == 404
        # accept
        r = post(b, f"/cp/{req['id']}/accept")
        assert r.status_code == 200, r.text
        assert r.json()["partner"]["user_id"] == aid
        assert r.json()["incoming"] == []  # c's request auto-cancelled
        assert a.get(f"{API}/cp/me").json()["partner"]["user_id"] == bid
        assert c.get(f"{API}/cp/me").json()["outgoing"] == []
        assert post(b, f"/cp/{r2['id']}/accept").status_code == 404
        # third party view
        tv = c.get(f"{API}/cp/user/{aid}").json()
        assert tv["partner"]["user_id"] == bid and tv["since"]
        assert c.get(f"{API}/users/{aid}").json()["cp_partner_id"] == bid
        # coupled restrictions
        assert post(c, f"/cp/request/{aid}").status_code == 400
        assert post(a, f"/cp/request/{cid}").status_code == 400
        # unpair
        assert post(c, "/cp/unpair").status_code == 400
        r = post(a, "/cp/unpair")
        assert r.status_code == 200 and r.json()["partner"] is None
        assert b.get(f"{API}/cp/me").json()["partner"] is None
        assert b.get(f"{API}/users/{bid}").json().get("cp_partner_id") is None

    def test_reject_and_cancel(self):
        a, b = new_user("cpr1"), new_user("cpr2")
        bid = b.me["user_id"]
        req = post(a, f"/cp/request/{bid}").json()
        assert post(b, f"/cp/{req['id']}/reject").status_code == 200
        assert b.get(f"{API}/cp/me").json()["incoming"] == []
        assert post(b, f"/cp/{req['id']}/accept").status_code == 404
        req = post(a, f"/cp/request/{bid}").json()
        r = post(a, f"/cp/{req['id']}/cancel")
        assert r.status_code == 200 and r.json()["outgoing"] == []
        assert a.get(f"{API}/cp/user/{bid}").json()["pending"] is None

    def test_cp_user_404(self):
        a = new_user("cp404")
        assert a.get(f"{API}/cp/user/user_nope").status_code == 404
