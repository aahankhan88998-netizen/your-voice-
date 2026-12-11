# Iteration 4: StarMaker-style singing - songs (language, lrc, cover, audio streaming) & covers (public/private recordings)
import io
import os
import struct
import uuid
import wave
import pytest
import requests
from pymongo import MongoClient
from dotenv import load_dotenv
from conftest import API, login, new_user, OWNER, track

load_dotenv("/app/backend/.env")
_db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]


def wav_bytes(secs=1.0, sr=8000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(b"".join(struct.pack("<h", (i * 37) % 2000 - 1000) for i in range(int(secs * sr))))
    return buf.getvalue()


PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")
LRC = "[00:00.50]TEST line one\n[00:02.00]TEST line two\n[00:04.00]TEST line three\n"


@pytest.fixture(scope="module")
def owner_s():
    return login(**OWNER)


@pytest.fixture(scope="module")
def user_s():
    return new_user("sing")


@pytest.fixture(scope="module")
def created_song(owner_s):
    files = {"audio": ("t.wav", wav_bytes(), "audio/wav"), "lrc": ("t.lrc", LRC.encode(), "text/plain"),
             "cover": ("c.png", PNG, "image/png")}
    r = owner_s.post(f"{API}/songs", data={"title": f"TEST_song_{uuid.uuid4().hex[:6]}", "artist": "TEST_artist", "language": "Punjabi", "lyrics": "ignored"}, files=files)
    assert r.status_code == 200, r.text
    song = r.json()
    yield song
    owner_s.delete(f"{API}/songs/{song['song_id']}")
    _db.songs.delete_one({"song_id": song["song_id"], "title": {"$regex": "^TEST_"}})


class TestSongs:
    def test_upload_song_fields(self, created_song):
        assert created_song["language"] == "Punjabi"
        assert created_song["artist"] == "TEST_artist"
        assert created_song["lyrics"] == LRC  # lrc file overrides lyrics field
        assert created_song["cover"].startswith("/api/files/")
        assert created_song["audio_url"].startswith("/api/files/")
        assert created_song["sample"] is False

    def test_list_songs_language_present(self, owner_s, created_song):
        r = owner_s.get(f"{API}/songs")
        assert r.status_code == 200
        data = r.json()
        assert all(isinstance(s.get("language"), str) and s["language"] for s in data)
        assert any(s["song_id"] == created_song["song_id"] and s["language"] == "Punjabi" for s in data)

    def test_upload_language_default_other(self, owner_s):
        r = owner_s.post(f"{API}/songs", data={"title": "TEST_nolang"}, files={"audio": ("t.wav", wav_bytes(0.3), "audio/wav")})
        assert r.status_code == 200, r.text
        sid = r.json()["song_id"]
        try:
            assert r.json()["language"] == "Other"
        finally:
            owner_s.delete(f"{API}/songs/{sid}")
            _db.songs.delete_one({"song_id": sid, "title": {"$regex": "^TEST_"}})

    def test_upload_song_forbidden_for_user(self, user_s):
        r = user_s.post(f"{API}/songs", data={"title": "TEST_x"}, files={"audio": ("t.wav", wav_bytes(0.2), "audio/wav")})
        assert r.status_code == 403

    def test_upload_song_rejects_non_audio(self, owner_s):
        r = owner_s.post(f"{API}/songs", data={"title": "TEST_bad"}, files={"audio": ("t.txt", b"hello", "text/plain")})
        assert r.status_code == 400

    def test_stream_uploaded_song_audio(self, user_s, created_song):
        r = user_s.get(f"{API}/songs/{created_song['song_id']}/audio")
        assert r.status_code == 200
        assert r.content[:4] == b"RIFF"
        assert len(r.content) == len(wav_bytes())

    def test_stream_seeded_external_song(self, user_s):
        songs = user_s.get(f"{API}/songs").json()
        ext = [s for s in songs if s["audio_url"] and not s["audio_url"].startswith("/api/files/")]
        if not ext:
            pytest.skip("no external seeded songs")
        r = user_s.get(f"{API}/songs/{ext[0]['song_id']}/audio", timeout=120)
        assert r.status_code == 200
        assert len(r.content) > 100000
        assert r.headers["content-type"].startswith("audio/")

    def test_stream_requires_auth(self, created_song):
        r = requests.get(f"{API}/songs/{created_song['song_id']}/audio")
        assert r.status_code == 401

    def test_stream_404(self, user_s):
        assert user_s.get(f"{API}/songs/nope_{uuid.uuid4().hex}/audio").status_code == 404


class TestCovers:
    def test_private_public_flow(self, user_s, owner_s, created_song):
        r = user_s.post(f"{API}/covers", data={"title": "TEST_rec_private", "draft": "true", "song_id": created_song["song_id"], "duration": "12.345"},
                        files={"audio": ("r.mp3", wav_bytes(0.5), "audio/mpeg")})
        assert r.status_code == 200, r.text
        c = r.json()
        cid = c["cover_id"]
        track("cover", cid)
        assert c["draft"] is True and c["duration"] == 12.3 and c["artist"] == "TEST_artist"
        assert c["song_id"] == created_song["song_id"] and c["art"] == created_song["cover"]
        # mine includes private
        mine = user_s.get(f"{API}/covers", params={"mine": "true"}).json()
        assert any(x["cover_id"] == cid and x["draft"] is True for x in mine)
        # public feed excludes private (for anyone)
        assert not any(x["cover_id"] == cid for x in owner_s.get(f"{API}/covers").json())
        assert not any(x["cover_id"] == cid for x in owner_s.get(f"{API}/covers", params={"user_id": user_s.me["user_id"]}).json())
        # other users cannot publish
        assert owner_s.post(f"{API}/covers/{cid}/publish").status_code == 404
        # publish
        assert user_s.post(f"{API}/covers/{cid}/publish").status_code == 200
        assert any(x["cover_id"] == cid for x in owner_s.get(f"{API}/covers").json())
        # back to private
        assert user_s.post(f"{API}/covers/{cid}/private").status_code == 200
        assert not any(x["cover_id"] == cid for x in owner_s.get(f"{API}/covers").json())
        assert owner_s.post(f"{API}/covers/{cid}/private").status_code == 404
        # delete
        assert user_s.delete(f"{API}/covers/{cid}").status_code == 200
        assert not any(x["cover_id"] == cid for x in user_s.get(f"{API}/covers", params={"mine": "true"}).json())

    def test_public_cover_visible(self, user_s, owner_s):
        r = user_s.post(f"{API}/covers", data={"title": "TEST_rec_public", "draft": "false", "duration": "3"},
                        files={"audio": ("r.mp3", wav_bytes(0.3), "audio/mpeg")})
        assert r.status_code == 200
        cid = r.json()["cover_id"]
        track("cover", cid)
        assert r.json()["draft"] is False and r.json()["song_id"] == ""
        assert any(x["cover_id"] == cid for x in owner_s.get(f"{API}/covers").json())
        user_s.delete(f"{API}/covers/{cid}")

    def test_cover_rejects_non_audio(self, user_s):
        r = user_s.post(f"{API}/covers", data={"title": "TEST_bad"}, files={"audio": ("r.txt", b"x", "text/plain")})
        assert r.status_code == 400

    def test_delete_other_users_cover_noop(self, user_s, owner_s):
        # non-owner delete should not remove someone else's cover
        r = user_s.post(f"{API}/covers", data={"title": "TEST_rec_keep", "draft": "true"}, files={"audio": ("r.mp3", wav_bytes(0.3), "audio/mpeg")})
        cid = r.json()["cover_id"]
        track("cover", cid)
        other = new_user("sing2")
        d = other.delete(f"{API}/covers/{cid}")
        print("non-owner delete status:", d.status_code)
        assert any(x["cover_id"] == cid for x in user_s.get(f"{API}/covers", params={"mine": "true"}).json())
