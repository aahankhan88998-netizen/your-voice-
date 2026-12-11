# Iter20: Battle race - concurrent song/end (singer auto-end + staff skip) must not skip Round 2
import concurrent.futures as cf
from tests.conftest import API, new_user, new_room


def test_double_end_does_not_skip_round2():
    host = new_user("b20rh")
    rid = new_room(host, "battle", "TEST_battle20_race")
    a, b = new_user("b20ra"), new_user("b20rb")
    for u in (host, a, b):
        assert u.post(f"{API}/rooms/{rid}/enter", json={}).status_code == 200
    sl = host.get(f"{API}/songs").json()
    assert a.post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": sl[0]["song_id"]}).status_code == 200
    assert b.post(f"{API}/rooms/{rid}/battle/pick", json={"song_id": sl[1]["song_id"]}).status_code == 200
    assert host.post(f"{API}/rooms/{rid}/battle/start").status_code == 200
    with cf.ThreadPoolExecutor(2) as ex:
        list(ex.map(lambda s: s.post(f"{API}/rooms/{rid}/song/end"), [a, host]))
    bt = host.get(f"{API}/rooms/{rid}/state").json()["battle"]
    host.patch(f"{API}/rooms/{rid}", json={"mode": "chat"})
    assert bt["status"] == "live" and bt["turn"] == "b", f"double end skipped round 2: {bt['status']} turn={bt['turn']}"
