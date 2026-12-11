# Phone OTP (Firebase) config + phone login rejection + email/ID login regression
import os
import requests

BASE_URL = os.environ.get('REACT_APP_BACKEND_URL').rstrip('/')


def test_phone_config_enabled():
    r = requests.get(f"{BASE_URL}/api/auth/phone/config")
    assert r.status_code == 200
    d = r.json()
    assert d["enabled"] is True
    for k in ("apiKey", "authDomain", "projectId", "appId"):
        assert isinstance(d[k], str) and d[k]


def test_phone_login_invalid_long_token():
    r = requests.post(f"{BASE_URL}/api/auth/phone", json={"id_token": "x" * 300})
    assert r.status_code in (400, 401), r.text
    assert "detail" in r.json()


def test_phone_login_fake_jwt_token():
    fake = "eyJhbGciOiJSUzI1NiIsImtpZCI6ImFiYyJ9.eyJzdWIiOiIxMjMifQ." + "a" * 100
    r = requests.post(f"{BASE_URL}/api/auth/phone", json={"id_token": fake})
    assert r.status_code in (400, 401), r.text


def test_phone_login_short_token_422():
    r = requests.post(f"{BASE_URL}/api/auth/phone", json={"id_token": "abc"})
    assert r.status_code == 422


def test_phone_login_missing_body():
    r = requests.post(f"{BASE_URL}/api/auth/phone", json={})
    assert r.status_code == 422


def test_email_login():
    r = requests.post(f"{BASE_URL}/api/auth/login", json={"email": "owner@ktvroom.com", "password": "Owner@123"})
    assert r.status_code == 200, r.text
    assert r.json().get("email") == "owner@ktvroom.com"


def test_id_login():
    r = requests.post(f"{BASE_URL}/api/auth/login", json={"email": "137977", "password": "Owner@123"})
    assert r.status_code == 200, r.text
    assert r.json().get("email") == "owner@ktvroom.com"


def test_wrong_password():
    r = requests.post(f"{BASE_URL}/api/auth/login", json={"email": "owner@ktvroom.com", "password": "nope12345"})
    assert r.status_code in (400, 401)
