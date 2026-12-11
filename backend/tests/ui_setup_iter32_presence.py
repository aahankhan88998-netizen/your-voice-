# Keeps owner presence fresh in 'Madhur Sangeet' so homeb sees owner in friends_online (UI test helper)
import os, time, requests
B = os.environ["REACT_APP_BACKEND_URL"].rstrip("/")
s = requests.Session()
s.post(f"{B}/api/auth/login", json={"email": "owner@ktvroom.com", "password": "Owner@123"})
for _ in range(int(os.environ.get("N", "30"))):
    r = s.post(f"{B}/api/rooms/bae6e3b35177463ab0cc32fa606303ee/enter", json={})
    print(r.status_code, flush=True)
    time.sleep(8)
