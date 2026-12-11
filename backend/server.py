from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

import io
import os
import json
import hmac
import hashlib
import uuid
import time
import random
import secrets
import asyncio
import logging
import re
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, List

import bcrypt
import jwt
import requests
from fastapi import FastAPI, APIRouter, HTTPException, Request, Response, UploadFile, File, Form, Depends, Query, WebSocket, WebSocketDisconnect
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
from collections import OrderedDict
from starlette.middleware.gzip import GZipMiddleware
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from moderation import image_blocked, local_abuse, text_blocked
from seed_data import SAMPLE_SONGS, SAMPLE_ROOMS, GIFTS

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

client = AsyncIOMotorClient(os.environ['MONGO_URL'], maxPoolSize=200)
db = client[os.environ['DB_NAME']]

JWT_ALGORITHM = "HS256"
APP_NAME = "ktvroom"
STORAGE_BASE = (os.environ.get("INTEGRATION_PROXY_URL") or "").strip() or "https://integrations.emergentagent.com"
STORAGE_URL = STORAGE_BASE.rstrip("/") + "/objstore/api/v1/storage"
EMERGENT_AUTH_URL = "https://demobackend.emergentagent.com/auth/v1/env/oauth/session-data"
SEAT_COUNT = 9
STALE_SECONDS = 30
POOL_GIFT = {"id": "golden_crystal", "name": "Golden Crystal", "price": 1000, "image": "/pool/golden_crystal.webp", "color": "#FFD700", "pool": True}
POOL_PCT, POOL_MAX_CAND, POOL_CAND_CHANCE, POOL_SECS = 0.30, 6, 0.2, 3600
GIFT_MAP = {g["id"]: g for g in GIFTS + [POOL_GIFT]}
OWNER_EMAILS = {e.strip().lower() for e in os.environ.get("OWNER_EMAILS", "").split(",") if e.strip()}
ITEM_TYPES = ("frame", "entry", "theme", "card", "gift", "banner")
EQUIP_TYPES = ("frame", "entry", "theme", "card")
SETTINGS: dict = {"welcome_coins": 5000, "welcome_message": "Welcome to Your Voice!", "welcome_frame": "", "welcome_entry": "",
                  "vip_levels": [{"level": i, "price": i * 10000, "badge": "", "frame": "", "entry": "", "card": ""} for i in range(1, 10)],
                  "wealth_levels": [], "charm_levels": [],
                  "recharge_packs": [{"inr": 10, "coins": 1000}, {"inr": 49, "coins": 5000}, {"inr": 99, "coins": 10000}, {"inr": 499, "coins": 50000}, {"inr": 999, "coins": 100000}],
                  "reaction_price": 10}


def tier(levels, value):
    best = None
    for lv in sorted(levels or [], key=lambda x: x.get("required", 0)):
        if value >= lv.get("required", 0):
            best = lv
    return best

app = FastAPI()
api = APIRouter(prefix="/api")


def now_ts() -> float:
    return time.time()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------- storage ----------------
storage_key = None


def init_storage(force: bool = False):
    global storage_key
    if storage_key and not force:
        return storage_key
    resp = requests.post(f"{STORAGE_URL}/init", json={"emergent_key": os.environ.get("EMERGENT_LLM_KEY")}, timeout=30)
    resp.raise_for_status()
    storage_key = resp.json()["storage_key"]
    return storage_key


def put_object(path: str, data: bytes, content_type: str) -> dict:
    key = init_storage()
    resp = requests.put(f"{STORAGE_URL}/objects/{path}", headers={"X-Storage-Key": key, "Content-Type": content_type}, data=data, timeout=120)
    resp.raise_for_status()
    return resp.json()


ALT_STORAGE_KEYS: Dict[str, str] = {}


def alt_storage_key() -> Optional[str]:
    k = os.environ.get("TRANSLATE_LLM_KEY")
    if not k or k == os.environ.get("EMERGENT_LLM_KEY"):
        return None
    if k not in ALT_STORAGE_KEYS:
        r = requests.post(f"{STORAGE_URL}/init", json={"emergent_key": k}, timeout=30)
        r.raise_for_status()
        ALT_STORAGE_KEYS[k] = r.json()["storage_key"]
    return ALT_STORAGE_KEYS[k]


def get_object(path: str):
    key = init_storage()
    resp = requests.get(f"{STORAGE_URL}/objects/{path}", headers={"X-Storage-Key": key}, timeout=60)
    if resp.status_code == 404 and (alt := alt_storage_key()):
        resp = requests.get(f"{STORAGE_URL}/objects/{path}", headers={"X-Storage-Key": alt}, timeout=60)
    resp.raise_for_status()
    return resp.content, resp.headers.get("Content-Type", "application/octet-stream")


def shrink_image(data: bytes, ctype: str, max_side: int = 1280) -> Optional[tuple]:
    if not ctype.startswith("image/") or ctype in ("image/gif", "image/svg+xml") or len(data) < 250_000:
        return None
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if getattr(im, "is_animated", False):
            return None
        im.thumbnail((max_side, max_side))
        out = io.BytesIO()
        if im.mode in ("RGBA", "LA", "P"):
            im.convert("RGBA").save(out, "WEBP", quality=82, method=4)
            res = (out.getvalue(), "image/webp")
        else:
            im.convert("RGB").save(out, "JPEG", quality=82, optimize=True, progressive=True)
            res = (out.getvalue(), "image/jpeg")
        return res if len(res[0]) < len(data) else None
    except Exception:
        return None


MODERATED_KINDS = {"avatars", "profile_bg", "rooms", "dm", "group", "gifs", "family", "song_covers", "group_avatars"}


async def save_upload(file: UploadFile, kind: str, user_id: str, allowed_prefix: str) -> str:
    ctype = file.content_type or "application/octet-stream"
    if not ctype.startswith(allowed_prefix):
        raise HTTPException(400, f"Only {allowed_prefix}* files allowed")
    data = await file.read()
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(400, "File too large (max 25MB)")
    ext = file.filename.rsplit(".", 1)[-1] if file.filename and "." in file.filename else "bin"
    if kind in MODERATED_KINDS and ctype.startswith("image/") and await image_blocked(data):
        raise HTTPException(400, "This photo looks sexual / adult and is not allowed")
    small = await asyncio.to_thread(shrink_image, data, ctype, 640 if kind == "avatars" else 1280)
    if small:
        data, ctype = small
        ext = "webp" if ctype == "image/webp" else "jpg"
    path = f"{APP_NAME}/{kind}/{user_id}/{uuid.uuid4()}.{ext}"
    result = await asyncio.to_thread(put_object, path, data, ctype)
    await db.files.insert_one({"storage_path": result["path"], "original_filename": file.filename, "content_type": ctype,
                               "size": result.get("size", len(data)), "owner_id": user_id, "is_deleted": False, "created_at": now_iso()})
    return f"/api/files/{result['path']}"


# ---------------- auth helpers ----------------
def hash_password(p: str) -> str:
    return bcrypt.hashpw(p.encode(), bcrypt.gensalt()).decode()


def verify_password(p: str, h: str) -> bool:
    return bcrypt.checkpw(p.encode(), h.encode())


def make_token(user_id: str, kind: str, delta: timedelta) -> str:
    return jwt.encode({"sub": user_id, "type": kind, "exp": datetime.now(timezone.utc) + delta}, os.environ["JWT_SECRET"], algorithm=JWT_ALGORITHM)


def set_cookie(resp: Response, name: str, value: str, max_age: int):
    resp.set_cookie(key=name, value=value, httponly=True, secure=True, samesite="none", max_age=max_age, path="/")


def issue_jwt_cookies(resp: Response, user_id: str):
    set_cookie(resp, "access_token", make_token(user_id, "access", timedelta(minutes=60)), 3600)
    set_cookie(resp, "refresh_token", make_token(user_id, "refresh", timedelta(days=7)), 604800)


def jwt_user_id(token: Optional[str], kind: str = "access") -> Optional[str]:
    if not token:
        return None
    try:
        payload = jwt.decode(token, os.environ["JWT_SECRET"], algorithms=[JWT_ALGORITHM])
        return payload["sub"] if payload.get("type") == kind else None
    except jwt.InvalidTokenError:
        return None


async def session_user_id(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    s = await db.user_sessions.find_one({"session_token": token}, {"_id": 0})
    if not s:
        return None
    exp = s["expires_at"]
    if isinstance(exp, str):
        exp = datetime.fromisoformat(exp)
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    return s["user_id"] if exp > datetime.now(timezone.utc) else None


async def resolve_user_id(cookies, headers) -> Optional[str]:
    uid = jwt_user_id(cookies.get("access_token")) or await session_user_id(cookies.get("session_token"))
    if uid:
        return uid
    auth = headers.get("Authorization", "") if headers else ""
    if auth.startswith("Bearer "):
        tok = auth[7:]
        return jwt_user_id(tok) or await session_user_id(tok)
    return None


_DEV_BANS = {"ids": set(), "fps": set(), "ts": 0}


async def device_banned(request: Request) -> bool:
    if now_ts() - _DEV_BANS["ts"] > 30:
        docs = await db.device_bans.find({}, {"_id": 0, "device_id": 1, "fp": 1}).to_list(100000)
        _DEV_BANS.update(ids={d["device_id"] for d in docs if d.get("device_id")}, fps={d["fp"] for d in docs if d.get("fp")}, ts=now_ts())
    did, fp = request.headers.get("x-device-id", ""), request.headers.get("x-device-fp", "")
    return bool(did and did in _DEV_BANS["ids"])


DEVICE_BAN_MSG = "This device has been banned. No ID can be used on this phone."


async def current_user(request: Request) -> dict:
    if await device_banned(request):
        raise HTTPException(403, DEVICE_BAN_MSG)
    uid = await resolve_user_id(request.cookies, request.headers)
    if not uid:
        raise HTTPException(401, "Not authenticated")
    user = await db.users.find_one({"user_id": uid}, {"_id": 0, "password_hash": 0})
    if not user:
        raise HTTPException(401, "User not found")
    if user.get("banned"):
        raise HTTPException(403, "Your ID has been banned")
    return user


def is_staff(user: dict) -> bool:
    return user.get("role") in ("owner", "admin")


def require_owner(user: dict):
    if user.get("role") != "owner":
        raise HTTPException(403, "Only owner can do this")


def is_developer(user: dict) -> bool:
    return user.get("role") == "owner" and (user.get("email") or "").lower() in OWNER_EMAILS


def require_developer(user: dict):
    if not is_developer(user):
        raise HTTPException(403, "Developer panel is only for the official owner")


def require_staff(user: dict):
    if not is_staff(user):
        raise HTTPException(403, "Only owner/admin can do this")


async def unique_display_id(coll: str) -> str:
    while True:
        did = str(random.randint(100000, 999999))
        if not await db[coll].find_one({"display_id": did}):
            return did


async def create_user(email: str, name: str, picture: str = "", password_hash: Optional[str] = None, role: str = "user") -> dict:
    if email.lower() in OWNER_EMAILS:
        role = "owner"
    eq0 = {k: {"item_id": "welcome", "url": SETTINGS[f"welcome_{k}"]} for k in ("frame", "entry") if SETTINGS.get(f"welcome_{k}")}
    doc = {"user_id": f"user_{uuid.uuid4().hex[:12]}", "display_id": await unique_display_id("users"), "email": email,
           "name": name, "picture": picture, "bio": "", "gender": "", "city": "", "role": role, "vip": role == "owner",
           "banned": False, "muted": False, "owned": [], "equipped": eq0, "coins": int(SETTINGS.get("welcome_coins", 0)), "exp": 0, "charm": 0,
           "welcome_rewarded": True, "created_at": now_iso()}
    wv = SETTINGS.get("welcome_ventry")
    if role != "owner" and wv and any(v["id"] == wv for v in VIDEO_ENTRIES):
        doc["video_entries"] = {wv: now_ts() + int(SETTINGS.get("welcome_ventry_days") or 7) * 86400}
        doc["video_entry_on"] = wv
    if password_hash:
        doc["password_hash"] = password_hash
    await db.users.insert_one(doc)
    doc.pop("_id", None)
    doc.pop("password_hash", None)
    if role != "owner" and SETTINGS.get("welcome_message"):
        await official_dm(doc["user_id"], SETTINGS["welcome_message"])
    if role != "owner" and doc["coins"]:
        await notify_user(doc["user_id"], "wallet", f"Welcome to Your Voice! {doc['coins']:,} new user coins have been credited to your wallet.")
    return doc


async def official_dm(to_id: str, text: str):
    official = await db.users.find_one({"email": {"$in": list(OWNER_EMAILS)}}, {"_id": 0}) or await db.users.find_one({"role": "owner"}, {"_id": 0})
    if official and official["user_id"] != to_id:
        await db.dms.insert_one({"id": uuid.uuid4().hex, "conv_id": "__".join(sorted([official["user_id"], to_id])),
                                 "from_id": official["user_id"], "to_id": to_id, "text": text, "read": False, "ts": now_ts()})


def level_of(u: dict) -> int:
    return 1 + int((u.get("exp", 0) / 100) ** 0.5)


def public_user(u: Optional[dict]) -> Optional[dict]:
    if not u:
        return None
    eq = u.get("equipped") or {}
    return {"user_id": u["user_id"], "display_id": u.get("display_id"), "name": u.get("name"), "picture": u.get("picture", ""),
            "role": u.get("role", "user"), "vip": bool(u.get("vip", False) and vip_alive(u)), "level": level_of(u), "active_level": active_level(u), "charm": u.get("charm", 0), "bio": u.get("bio", ""),
            "gender": u.get("gender", ""), "city": u.get("city", ""), "muted": u.get("muted", False),
            "frame": cp_frame_ok(u, (eq.get("frame") or {})), "bubble": "cp" if cp_item_alive(u, "cp_bubble") and u.get("bubble") == "cp" and u.get("cp_partner_id") else None, "card": (eq.get("card") or {}).get("url"), "entry": (eq.get("entry") or {}).get("url"),
            "profile_bg": u.get("profile_bg", ""), "cp_partner_id": u.get("cp_partner_id"), "cp_level": cp_level(u.get("cp_points", 0)), "tags": user_tags(u), **privacy_badges(u)}


PRIVACY_DEFAULTS = {"stealth": False, "online_status": True, "hide_wealth": False, "hide_noble": False, "private_message": "everyone", "accept_calls": True, "show_follows": True, "notif_off": []}
PRIVACY_VIP = ("stealth", "hide_wealth", "hide_noble")


def privacy_of(u: Optional[dict]) -> dict:
    p = (u or {}).get("privacy") or {}
    return {k: p.get(k, v) for k, v in PRIVACY_DEFAULTS.items()}


def is_vip(u: dict) -> bool:
    return u.get("role") == "owner" or (vip_alive(u) and u.get("vip_level", 0) > 0) or bool(u.get("vip") and vip_alive(u))


def privacy_on(u: Optional[dict], key: str) -> bool:
    return bool(u) and bool(privacy_of(u)[key]) and (key not in PRIVACY_VIP or is_vip(u))


def privacy_badges(u: dict) -> dict:
    b = level_badges(u)
    if privacy_on(u, "hide_wealth"):
        b.update(wealth_level=0, wealth_badge="")
    if privacy_on(u, "hide_noble"):
        b.update(vip_badge="")
    return b


def cp_item_alive(u: dict, item: str) -> bool:
    return (u.get("cp_items") or {}).get(item, 0) > now_ts()


def cp_frame_ok(u: dict, fr: dict):
    if fr.get("item_id") == "cp_frame" and not cp_item_alive(u, "cp_frame"):
        return None
    return fr.get("url")


TAGS = ("official_admin", "track_uploader", "best_singer")


def user_tags(u: dict) -> list:
    t = set(u.get("tags") or [])
    if u.get("role") == "admin":
        t.add("official_admin")
    if u.get("track_uploader"):
        t.add("track_uploader")
    return [x for x in TAGS if x in t]


VIP_DAYS = 30


def vip_alive(u: dict) -> bool:
    return u.get("role") == "owner" or (u.get("vip_expires_at") or 0) > now_ts()


def wealth_crown(lv: int) -> str:
    if lv <= 0:
        return ""
    return f"/badges/wealth_{'red' if lv >= 20 else 'purple' if lv >= 15 else 'green' if lv >= 10 else 'black'}.webp"


DEFAULT_CHARM_LEVELS = [{"level": i, "required": int(round(500 * 1.13 ** (i - 1), -1)), "reward": 0, "badge": ""} for i in range(1, 101)]


def charm_levels() -> list:
    return [x for x in (SETTINGS.get("charm_levels") or DEFAULT_CHARM_LEVELS) if x.get("level", 0) <= 100]


def charm_crown(lv: int) -> str:
    if lv <= 0:
        return ""
    name = "rainbow" if lv >= 75 else "gold" if lv >= 50 else "blue" if lv >= 35 else "silver" if lv >= 20 else "pink" if lv >= 10 else "rose"
    return f"/badges/charm_{name}.webp"


def level_badges(u: dict) -> dict:
    w = tier(SETTINGS.get("wealth_levels"), u.get("exp", 0))
    c = tier(charm_levels(), u.get("charm", 0))
    vl = u.get("vip_level", 0) if vip_alive(u) else 0
    if u.get("role") == "owner" and not vl:
        vl = 9  # owner IDs are always VIP 9 for free (owner can switch level from the Noble page)
    v = next((x for x in SETTINGS.get("vip_levels", []) if x["level"] == vl), None)
    return {"wealth_level": w["level"] if w else 0, "wealth_badge": wealth_crown(w["level"] if w else 0),
            "charm_level": c["level"] if c else 0, "charm_badge": charm_crown(c["level"] if c else 0),
            "vip_level": vl, "vip_badge": (v or {}).get("badge", "")}


def active_level(u: dict) -> int:
    return 1 + int((u.get("active_exp", 0) / 10) ** 0.5)


def next_need(levels, value):
    cur = tier(levels, value)
    cl = cur["level"] if cur else 0
    nxt = next((lv for lv in sorted(levels or [], key=lambda x: x.get("level", 0)) if lv.get("level", 0) > cl), None)
    return {"next_level": nxt["level"], "need": max(0, nxt["required"] - value), "next_required": nxt["required"]} if nxt else None


def level_progress(u: dict) -> dict:
    al, ax = active_level(u), u.get("active_exp", 0)
    return {"wealth": {"value": u.get("exp", 0), **(next_need(SETTINGS.get("wealth_levels"), u.get("exp", 0)) or {})},
            "charm": {"value": u.get("charm", 0), **(next_need(charm_levels(), u.get("charm", 0)) or {})},
            "active": {"level": al, "value": ax, "next_level": al + 1, "need": 10 * al * al - ax, "next_required": 10 * al * al}}


def me_view(u: dict) -> dict:
    d = public_user(u)
    d.update({"email": u.get("email"), "coins": u.get("coins", 0), "diamonds": u.get("diamonds", 0), "unlimited": u.get("role") == "owner", "banned": u.get("banned", False), "device_banned": u.get("device_banned", False),
              "owned": u.get("owned", []), "equipped": u.get("equipped", {}), "developer": is_developer(u), "referral_access": bool(u.get("referral_access")) or is_developer(u) or u.get("role") == "owner",
              "vip_expires_at": None if u.get("role") == "owner" else u.get("vip_expires_at"),
              "track_uploader": bool(u.get("track_uploader")) or is_staff(u), "progress": level_progress(u)})
    return d


async def add_active(user_id: str, n: int):
    await db.users.update_one({"user_id": user_id}, {"$inc": {"active_exp": n}})


async def notify_user(to_id: str, kind: str, text: str, from_user: Optional[dict] = None, ref: Optional[str] = None):
    if from_user and from_user["user_id"] == to_id:
        return
    tgt = await db.users.find_one({"user_id": to_id}, {"_id": 0, "privacy": 1})
    off = privacy_of(tgt)["notif_off"]
    if kind in off or (kind == "room_gift" and "gift" in off):
        return
    await db.notifications.insert_one({"id": uuid.uuid4().hex, "user_id": to_id, "type": kind, "text": text, "ref": ref,
                                       "from": public_user(from_user) if from_user else None, "read": False, "ts": now_ts()})


async def users_by_ids(ids) -> Dict[str, dict]:
    ids = [i for i in set(ids) if i]
    if not ids:
        return {}
    docs = await db.users.find({"user_id": {"$in": ids}}, {"_id": 0, "password_hash": 0}).to_list(500)
    return {d["user_id"]: d for d in docs}


# ---------------- auth routes ----------------
class RegisterIn(BaseModel):
    email: str
    password: str = Field(min_length=6)
    name: str = Field(min_length=1, max_length=40)


class LoginIn(BaseModel):
    email: str
    password: str


@api.post("/auth/register")
async def register(body: RegisterIn, response: Response, request: Request):
    if await device_banned(request):
        raise HTTPException(403, DEVICE_BAN_MSG)
    email = body.email.strip().lower()
    if "@" not in email:
        raise HTTPException(400, "Invalid email")
    if await db.users.find_one({"email": email}):
        raise HTTPException(400, "Email already registered")
    user = await create_user(email, body.name.strip(), password_hash=hash_password(body.password))
    issue_jwt_cookies(response, user["user_id"])
    return me_view(user)


@api.post("/auth/login")
async def login(body: LoginIn, request: Request, response: Response):
    if await device_banned(request):
        raise HTTPException(403, DEVICE_BAN_MSG)
    email = body.email.strip().lower()
    ident = f"login:{email}"
    att = await db.login_attempts.find_one({"identifier": ident})
    if att and att.get("count", 0) >= 5 and att.get("locked_until", 0) > now_ts():
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes")
    ipk = f"ip:{(request.headers.get('x-forwarded-for') or (request.client.host if request.client else '')).split(',')[0].strip()}"
    ipa = await db.login_attempts.find_one({"identifier": ipk})
    if ipa and ipa.get("count", 0) >= 20 and ipa.get("locked_until", 0) > now_ts():
        raise HTTPException(429, "Too many login attempts from this network. Try again in 15 minutes")
    user = await db.users.find_one({"display_id": email} if email.isdigit() else {"email": email})
    if not user or not user.get("password_hash") or not verify_password(body.password, user["password_hash"]):
        count = (att.get("count", 0) if att and att.get("locked_until", 0) > now_ts() - 900 else 0) + 1
        await db.login_attempts.update_one({"identifier": ident}, {"$set": {"count": count, "locked_until": now_ts() + 900}}, upsert=True)
        ipc = (ipa.get("count", 0) if ipa and ipa.get("locked_until", 0) > now_ts() - 900 else 0) + 1
        await db.login_attempts.update_one({"identifier": ipk}, {"$set": {"count": ipc, "locked_until": now_ts() + 900}}, upsert=True)
        raise HTTPException(401, "Invalid ID/email or password")
    if user.get("banned"):
        raise HTTPException(403, "Your ID has been banned")
    await db.login_attempts.delete_one({"identifier": ident})
    issue_jwt_cookies(response, user["user_id"])
    return me_view(user)


@api.post("/auth/refresh")
async def refresh(request: Request, response: Response):
    uid = jwt_user_id(request.cookies.get("refresh_token"), "refresh")
    if not uid:
        raise HTTPException(401, "Invalid refresh token")
    set_cookie(response, "access_token", make_token(uid, "access", timedelta(minutes=60)), 3600)
    return {"ok": True}


class GoogleIn(BaseModel):
    session_id: str


@api.post("/auth/google/session")
async def google_session(body: GoogleIn, response: Response, request: Request):
    if await device_banned(request):
        raise HTTPException(403, DEVICE_BAN_MSG)
    r = await asyncio.to_thread(requests.get, EMERGENT_AUTH_URL, headers={"X-Session-ID": body.session_id}, timeout=20)
    if r.status_code != 200:
        raise HTTPException(401, "Google login failed")
    data = r.json()
    email = data["email"].lower()
    user = await db.users.find_one({"email": email}, {"_id": 0, "password_hash": 0})
    if not user:
        user = await create_user(email, data.get("name") or email.split("@")[0], data.get("picture", ""))
    elif not user.get("picture") and data.get("picture"):
        await db.users.update_one({"user_id": user["user_id"]}, {"$set": {"picture": data["picture"]}})
        user["picture"] = data["picture"]
    if email in OWNER_EMAILS and user.get("role") != "owner":
        await db.users.update_one({"user_id": user["user_id"]}, {"$set": {"role": "owner", "vip": True}})
        user.update({"role": "owner", "vip": True})
    if user.get("banned"):
        raise HTTPException(403, "Your ID has been banned")
    await db.user_sessions.insert_one({"user_id": user["user_id"], "session_token": data["session_token"],
                                       "expires_at": datetime.now(timezone.utc) + timedelta(days=7), "created_at": now_iso()})
    set_cookie(response, "session_token", data["session_token"], 604800)
    return me_view(user)


# ---------------- phone OTP login (Firebase Phone Auth) ----------------
# Firebase sends the real SMS OTP and verifies the code on the client; the backend only trusts
# a Firebase ID token whose signature, audience (project id) and phone claim it verifies itself.
def firebase_cfg() -> dict:
    env = lambda k: os.environ.get(k, "").strip().strip('"').strip("'").strip()
    return {"apiKey": env("FIREBASE_API_KEY"), "authDomain": env("FIREBASE_AUTH_DOMAIN"), "projectId": env("FIREBASE_PROJECT_ID"), "appId": env("FIREBASE_APP_ID")}


@api.get("/auth/phone/config")
async def phone_config():
    c = firebase_cfg()
    key_ok = c["apiKey"].startswith("AIza") and len(c["apiKey"]) >= 35
    return {"enabled": all(c.values()) and key_ok, **c}


class PhoneIn(BaseModel):
    id_token: str = Field(min_length=20)


def _verify_firebase(token: str, project_id: str) -> dict:
    from google.oauth2 import id_token as g_id_token
    from google.auth.transport import requests as g_requests
    return g_id_token.verify_firebase_token(token, g_requests.Request(), audience=project_id)


@api.post("/auth/phone")
async def phone_login(body: PhoneIn, response: Response, request: Request):
    if await device_banned(request):
        raise HTTPException(403, DEVICE_BAN_MSG)
    project_id = firebase_cfg()["projectId"]
    if not project_id:
        raise HTTPException(503, "Phone login is not configured yet")
    try:
        claims = await asyncio.to_thread(_verify_firebase, body.id_token, project_id)
    except Exception:
        raise HTTPException(401, "OTP verification failed. Please try again")
    phone = (claims or {}).get("phone_number")
    if not phone or (claims.get("firebase") or {}).get("sign_in_provider") != "phone":
        raise HTTPException(401, "OTP verification failed. Please try again")
    user = await db.users.find_one({"phone": phone}, {"_id": 0, "password_hash": 0})
    if not user:
        digits = "".join(ch for ch in phone if ch.isdigit())
        await create_user(f"{digits}@phone.yourvoice.app", f"User{digits[-4:]}")
        await db.users.update_one({"email": f"{digits}@phone.yourvoice.app"}, {"$set": {"phone": phone}})
        user = await db.users.find_one({"phone": phone}, {"_id": 0, "password_hash": 0})
    if user.get("banned"):
        raise HTTPException(403, "Your ID has been banned")
    issue_jwt_cookies(response, user["user_id"])
    return me_view(user)


@api.get("/auth/me")
async def auth_me(user=Depends(current_user)):
    return me_view(user)


@api.post("/auth/logout")
async def logout(request: Request, response: Response):
    st = request.cookies.get("session_token")
    if st:
        await db.user_sessions.delete_one({"session_token": st})
    for c in ("access_token", "refresh_token", "session_token"):
        response.delete_cookie(c, path="/", secure=True, samesite="none")
    return {"ok": True}


# ---------------- files ----------------
FILE_CACHE: "OrderedDict[str, tuple]" = OrderedDict()


@api.get("/files/{path:path}")
async def get_file(path: str, user=Depends(current_user)):
    rec = await db.files.find_one({"storage_path": path, "is_deleted": False}, {"_id": 0})
    if not rec:
        raise HTTPException(404, "File not found")
    hit = FILE_CACHE.get(path)
    if hit:
        FILE_CACHE.move_to_end(path)
        data, ctype = hit
        rec["content_type"] = ctype
    else:
        data, ctype = await asyncio.to_thread(get_object, path)
        small = await asyncio.to_thread(shrink_image, data, rec.get("content_type", ctype), 640 if "/avatars/" in path else 1280)
        if small:
            data, ctype = small
            rec["content_type"] = ctype
        if len(data) <= 3_000_000:
            FILE_CACHE[path] = (data, rec.get("content_type", ctype))
            while len(FILE_CACHE) > 400:
                FILE_CACHE.popitem(last=False)
    return Response(content=data, media_type=rec.get("content_type", ctype), headers={"Cache-Control": "private, max-age=604800, immutable"})


# ---------------- profile / users / follow ----------------
@api.patch("/me")
async def update_me(name: Optional[str] = Form(None), bio: Optional[str] = Form(None), gender: Optional[str] = Form(None),
                    city: Optional[str] = Form(None), avatar: Optional[UploadFile] = File(None),
                    background: Optional[UploadFile] = File(None), user=Depends(current_user)):
    upd = {}
    if gender is not None:
        if gender not in ("", "male", "female", "other"):
            raise HTTPException(400, "Invalid gender")
        upd["gender"] = gender
    if city is not None:
        upd["city"] = city.strip()[:40]
    if name is not None and name.strip():
        upd["name"] = name.strip()[:40]
    if bio is not None:
        upd["bio"] = bio[:160]
    if avatar is not None:
        upd["picture"] = await save_upload(avatar, "avatars", user["user_id"], "image/")
    if background is not None:
        upd["profile_bg"] = await save_upload(background, "profile_bg", user["user_id"], "image/")
    if upd:
        await db.users.update_one({"user_id": user["user_id"]}, {"$set": upd})
    user.update(upd)
    return me_view(user)


@api.get("/users/search")
async def search_users(q: str = Query(..., min_length=1), user=Depends(current_user)):
    q = q.strip()
    import re
    rx = {"$regex": re.escape(q), "$options": "i"}
    docs = await db.users.find({"$or": [{"display_id": q}, {"name": rx}]}, {"_id": 0, "password_hash": 0}).limit(30).to_list(30)
    following = {f["following_id"] for f in await db.follows.find({"follower_id": user["user_id"]}, {"_id": 0}).to_list(2000)}
    return [{**public_user(d), "is_following": d["user_id"] in following} for d in docs]


@api.get("/users/{user_id}")
async def get_user(user_id: str, user=Depends(current_user)):
    u = await db.users.find_one({"user_id": user_id}, {"_id": 0, "password_hash": 0})
    if not u:
        raise HTTPException(404, "User not found")
    followers = await db.follows.count_documents({"following_id": user_id})
    following = await db.follows.count_documents({"follower_id": user_id})
    is_following = bool(await db.follows.find_one({"follower_id": user["user_id"], "following_id": user_id}))
    if user_id != user["user_id"] and not privacy_on(user, "stealth"):
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        res = await db.profile_visits.update_one({"visitor_id": user["user_id"], "user_id": user_id, "day": day},
                                                 {"$setOnInsert": {"ts": now_ts()}}, upsert=True)
        if res.upserted_id is not None:
            await notify_user(user_id, "visit", "visited your profile", user)
    likes = await db.covers.aggregate([{"$match": {"user_id": user_id, "deleted": {"$ne": True}}},
                                       {"$group": {"_id": None, "n": {"$sum": {"$size": {"$ifNull": ["$liked_by", []]}}}, "c": {"$sum": 1}}}]).to_list(1)
    visitors = await db.profile_visits.count_documents({"user_id": user_id})
    hide_f = user_id != user["user_id"] and not privacy_of(u)["show_follows"]
    return {**public_user(u), "followers": None if hide_f else followers, "following": None if hide_f else following, "is_following": is_following,
            "likes": likes[0]["n"] if likes else 0, "covers_count": likes[0]["c"] if likes else 0, "visitors": visitors,
            "family": await db.families.find_one({"members": user_id}, {"_id": 0, "family_id": 1, "name": 1, "avatar": 1})}


@api.post("/users/{user_id}/follow")
async def toggle_follow(user_id: str, user=Depends(current_user)):
    if user_id == user["user_id"]:
        raise HTTPException(400, "You cannot follow yourself")
    if not await db.users.find_one({"user_id": user_id}):
        raise HTTPException(404, "User not found")
    q = {"follower_id": user["user_id"], "following_id": user_id}
    if await db.follows.find_one(q):
        await db.follows.delete_one(q)
        return {"is_following": False}
    await db.follows.insert_one({**q, "created_at": now_iso()})
    await notify_user(user_id, "follow", "started following you", user)
    return {"is_following": True}


@api.get("/users/{user_id}/connections")
async def connections(user_id: str, kind: str = Query("followers"), user=Depends(current_user)):
    if user_id != user["user_id"] and not privacy_of(await db.users.find_one({"user_id": user_id}, {"_id": 0, "privacy": 1}))["show_follows"]:
        raise HTTPException(403, "Due to the privacy settings, you cannot view this")
    if kind == "visitors":
        rows = await db.profile_visits.aggregate([{"$match": {"user_id": user_id}}, {"$group": {"_id": "$visitor_id", "ts": {"$max": "$ts"}}}, {"$sort": {"ts": -1}}, {"$limit": 300}]).to_list(300)
        ids = [r["_id"] for r in rows]
    elif kind == "followers":
        ids = [f["follower_id"] for f in await db.follows.find({"following_id": user_id}, {"_id": 0}).to_list(500)]
    else:
        ids = [f["following_id"] for f in await db.follows.find({"follower_id": user_id}, {"_id": 0}).to_list(500)]
    m = await users_by_ids(ids)
    return [public_user(m[i]) for i in ids if i in m]


# ---------------- gifts ----------------
def item_gift(i: dict) -> dict:
    return {"id": i["item_id"], "name": i["name"], "price": i["price"], "image": i["image"], "color": "#FFD700"}


@api.get("/gifts")
async def list_gifts():
    extra = await db.store_items.find({"type": "gift", "deleted": {"$ne": True}}, {"_id": 0}).sort("price", 1).to_list(200)
    return GIFTS + [POOL_GIFT] + [item_gift(i) for i in extra]


# ---------------- diamond wallet ----------------
# receiver gets 1 diamond per gifted coin; 100 diamonds exchange to 35 coins (same as reference app)
EXCHANGE_DIAMONDS, EXCHANGE_COINS = 100, 35
EXCHANGE_OPTIONS = [100, 600, 2000, 4000, 10000]


def diamonds_to_coins(d: int) -> int:
    return d * EXCHANGE_COINS // EXCHANGE_DIAMONDS


class ExchangeIn(BaseModel):
    diamonds: int = Field(ge=EXCHANGE_DIAMONDS)


def gift_diamonds(coins: int) -> int:
    return int(coins) * int(SETTINGS.get("diamond_pct", 4)) // 100


def withdraw_cfg() -> dict:
    return {"enabled": bool(SETTINGS.get("withdraw_enabled")), "diamonds_per_inr": int(SETTINGS.get("withdraw_rate") or 100),
            "min_inr": int(SETTINGS.get("withdraw_min_inr") or 100), "daily_max_inr": int(SETTINGS.get("withdraw_daily_max") or 0)}


class WithdrawIn(BaseModel):
    diamonds: int = Field(ge=1)
    upi_id: str = Field(min_length=3, max_length=80)


@api.post("/wallet/withdraw")
async def wallet_withdraw(body: WithdrawIn, user=Depends(current_user)):
    cfg = withdraw_cfg()
    if not cfg["enabled"]:
        raise HTTPException(400, "Withdrawal is coming soon")
    inr = body.diamonds // cfg["diamonds_per_inr"]
    if inr < cfg["min_inr"]:
        raise HTTPException(400, f"Minimum withdrawal is ₹{cfg['min_inr']} ({cfg['min_inr'] * cfg['diamonds_per_inr']:,} diamonds)")
    if cfg["daily_max_inr"]:
        rows = await db.withdrawals.aggregate([{"$match": {"user_id": user["user_id"], "status": {"$ne": "rejected"}, "ts": {"$gte": period_start("today")}}},
                                               {"$group": {"_id": None, "inr": {"$sum": "$inr"}}}]).to_list(1)
        left = cfg["daily_max_inr"] - (rows[0]["inr"] if rows else 0)
        if inr > left:
            raise HTTPException(400, f"Daily limit is ₹{cfg['daily_max_inr']:,}. You can withdraw ₹{max(0, left):,} more today")
    used = inr * cfg["diamonds_per_inr"]
    r = await db.users.find_one_and_update({"user_id": user["user_id"], "diamonds": {"$gte": used}}, {"$inc": {"diamonds": -used}}, projection={"_id": 0, "diamonds": 1}, return_document=True)
    if not r:
        raise HTTPException(400, "Not enough diamonds")
    doc = {"id": uuid.uuid4().hex, "user_id": user["user_id"], "diamonds": used, "inr": inr, "upi_id": body.upi_id.strip(), "status": "pending", "ts": now_ts()}
    await db.withdrawals.insert_one(doc)
    await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": user["user_id"], "kind": "withdraw", "diamonds": -used, "coins": 0, "note": f"Withdrawal request ₹{inr:,} to {doc['upi_id']}", "ts": now_ts()})
    await notify_user(user["user_id"], "wallet", f"Your withdrawal request of ₹{inr:,} ({used:,} diamonds) to UPI {doc['upi_id']} was submitted. It will be paid after review.")
    return {"ok": True, "diamonds": r["diamonds"], "inr": inr}


@api.get("/wallet/withdrawals")
async def my_withdrawals(user=Depends(current_user)):
    return await db.withdrawals.find({"user_id": user["user_id"]}, {"_id": 0}).sort("ts", -1).limit(100).to_list(100)


@api.get("/dev/withdrawals")
async def dev_withdrawals(status: str = "pending", user=Depends(current_user)):
    require_developer(user)
    docs = await db.withdrawals.find({"status": status}, {"_id": 0}).sort("ts", -1).limit(200).to_list(200)
    us = await users_by_ids([d["user_id"] for d in docs])
    return [{**d, "user": public_user(us.get(d["user_id"]))} for d in docs]


@api.post("/dev/withdrawals/{wid}/{action}")
async def dev_withdraw_action(wid: str, action: str, user=Depends(current_user)):
    require_developer(user)
    if action not in ("approve", "reject"):
        raise HTTPException(400, "Invalid action")
    d = await db.withdrawals.find_one_and_update({"id": wid, "status": "pending"}, {"$set": {"status": action + "d", "done_at": now_ts()}})
    if not d:
        raise HTTPException(404, "Request not found")
    if action == "approve":
        await notify_user(d["user_id"], "wallet", f"Your withdrawal of ₹{d['inr']:,} to UPI {d['upi_id']} has been paid on {ist_stamp()}.")
    else:
        await db.users.update_one({"user_id": d["user_id"]}, {"$inc": {"diamonds": d["diamonds"]}})
        await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": d["user_id"], "kind": "withdraw_refund", "diamonds": d["diamonds"], "coins": 0, "note": "Withdrawal rejected · diamonds returned", "ts": now_ts()})
        await notify_user(d["user_id"], "wallet", f"Your withdrawal of ₹{d['inr']:,} was rejected. {d['diamonds']:,} diamonds have been returned to your account.")
    return {"ok": True}


@api.get("/wallet")
async def wallet(user=Depends(current_user)):
    u = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "coins": 1, "diamonds": 1, "role": 1})
    return {"coins": u.get("coins", 0), "unlimited": u.get("role") == "owner", "diamonds": u.get("diamonds", 0),
            "rate": {"diamonds": EXCHANGE_DIAMONDS, "coins": EXCHANGE_COINS}, "min": EXCHANGE_DIAMONDS,
            "options": [{"diamonds": d, "coins": diamonds_to_coins(d)} for d in EXCHANGE_OPTIONS], "withdraw": withdraw_cfg()}


@api.post("/wallet/exchange")
async def wallet_exchange(body: ExchangeIn, user=Depends(current_user)):
    coins = diamonds_to_coins(body.diamonds)
    r = await db.users.find_one_and_update({"user_id": user["user_id"], "diamonds": {"$gte": body.diamonds}},
                                           {"$inc": {"diamonds": -body.diamonds, "coins": coins}}, projection={"_id": 0, "coins": 1, "diamonds": 1}, return_document=True)
    if not r:
        raise HTTPException(400, "Not enough diamonds")
    await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": user["user_id"], "kind": "exchange", "diamonds": -body.diamonds,
                                     "coins": coins, "note": f"Exchanged {body.diamonds} diamonds", "ts": now_ts()})
    return {"ok": True, "coins": r.get("coins", 0), "diamonds": r.get("diamonds", 0), "got": coins}


@api.get("/wallet/history")
async def wallet_history(user=Depends(current_user)):
    return await db.wallet_logs.find({"user_id": user["user_id"]}, {"_id": 0}).sort("ts", -1).to_list(100)


async def find_gift(gift_id: str) -> Optional[dict]:
    if gift_id in GIFT_MAP:
        return GIFT_MAP[gift_id]
    lg = await db.lucky_gifts.find_one({"gift_id": gift_id, "deleted": {"$ne": True}}, {"_id": 0})
    if lg:
        return {**lucky_view(lg), "return_pct": lg.get("return_pct", 0)}
    i = await db.store_items.find_one({"item_id": gift_id, "type": "gift", "deleted": {"$ne": True}}, {"_id": 0})
    return item_gift(i) if i else None


def lucky_view(g: dict) -> dict:
    return {"id": g["gift_id"], "name": g["name"], "price": g["price"], "image": g.get("image", ""), "color": "#FF2A85", "icon": "gem", "lucky": True, "return_pct": g.get("return_pct", 0)}


LUCKY_TABLE = [(1, 50), (2, 25), (5, 12), (10, 7), (50, 4), (100, 1.5), (500, 0.5)]
LUCKY_MEAN = sum(m * w for m, w in LUCKY_TABLE) / sum(w for _, w in LUCKY_TABLE)


def lucky_roll(count: int, pct: float) -> tuple:
    p = min(1.0, max(0.0, pct / 100) / LUCKY_MEAN)
    wins = sum(1 for _ in range(count) if random.random() < p)
    if not wins:
        return 0, 0
    picks = random.choices([m for m, _ in LUCKY_TABLE], [w for _, w in LUCKY_TABLE], k=wins)
    return sum(picks), max(picks)


@api.get("/gifts/lucky")
async def list_lucky_gifts(user=Depends(current_user)):
    docs = await db.lucky_gifts.find({"deleted": {"$ne": True}}, {"_id": 0}).sort("price", 1).to_list(200)
    return [lucky_view(d) for d in docs]


@api.get("/dev/lucky-gifts")
async def dev_lucky_gifts(user=Depends(current_user)):
    require_developer(user)
    return await db.lucky_gifts.find({"deleted": {"$ne": True}}, {"_id": 0}).sort("price", 1).to_list(200)


@api.post("/dev/lucky-gifts")
async def dev_add_lucky(name: str = Form(...), price: int = Form(...), return_pct: float = Form(...),
                        image: Optional[UploadFile] = File(None), user=Depends(current_user)):
    require_developer(user)
    if not (1 <= price <= 1_000_000) or not (0 <= return_pct <= 500) or not name.strip():
        raise HTTPException(400, "Name, price (1-1000000) aur return % (0-500) sahi daalo")
    url = await save_upload(image, "gifts", user["user_id"], "image/") if image is not None else ""
    doc = {"gift_id": "lucky_" + uuid.uuid4().hex[:10], "name": name.strip()[:30], "price": price, "return_pct": return_pct,
           "image": url, "created_at": now_iso()}
    await db.lucky_gifts.insert_one(doc)
    doc.pop("_id", None)
    return doc


class LuckyPatchIn(BaseModel):
    name: Optional[str] = None
    price: Optional[int] = Field(default=None, ge=1, le=1_000_000)
    return_pct: Optional[float] = Field(default=None, ge=0, le=500)


@api.patch("/dev/lucky-gifts/{gift_id}")
async def dev_patch_lucky(gift_id: str, body: LuckyPatchIn, user=Depends(current_user)):
    require_developer(user)
    upd = {k: v for k, v in body.model_dump().items() if v is not None}
    if "name" in upd:
        upd["name"] = upd["name"].strip()[:30]
    res = await db.lucky_gifts.update_one({"gift_id": gift_id, "deleted": {"$ne": True}}, {"$set": upd})
    if not res.matched_count:
        raise HTTPException(404, "Lucky gift not found")
    return await db.lucky_gifts.find_one({"gift_id": gift_id}, {"_id": 0})


@api.delete("/dev/lucky-gifts/{gift_id}")
async def dev_delete_lucky(gift_id: str, user=Depends(current_user)):
    require_developer(user)
    res = await db.lucky_gifts.update_one({"gift_id": gift_id}, {"$set": {"deleted": True}})
    if not res.matched_count:
        raise HTTPException(404, "Lucky gift not found")
    return {"ok": True}


# ---------------- songs ----------------
def song_view(s: dict) -> dict:
    return {**{k: s.get(k) for k in ("song_id", "title", "artist", "lyrics", "audio_url", "cover", "uploaded_by", "sample")},
            "language": s.get("language") or "Other"}


@api.get("/songs")
async def list_songs(user=Depends(current_user)):
    docs = await db.songs.find({"deleted": {"$ne": True}}, {"_id": 0}).sort("created_at", -1).to_list(500)
    return [song_view(s) for s in docs]


@api.post("/songs")
async def upload_song(title: str = Form(...), artist: str = Form(""), lyrics: str = Form(""), language: str = Form(""),
                      audio: UploadFile = File(...), lrc: Optional[UploadFile] = File(None), cover: Optional[UploadFile] = File(None),
                      user=Depends(current_user)):
    if not (is_staff(user) or user.get("track_uploader")):
        raise HTTPException(403, "Only owner/admin or track uploaders can upload songs")
    if lrc is not None:
        lyrics = (await lrc.read()).decode("utf-8", errors="ignore")
    url = await save_upload(audio, "songs", user["user_id"], "audio/")
    cover_url = await save_upload(cover, "song_covers", user["user_id"], "image/") if cover is not None else ""
    doc = {"song_id": uuid.uuid4().hex, "title": title.strip()[:80], "artist": artist.strip()[:60], "lyrics": lyrics[:60000],
           "language": language.strip()[:30] or "Other", "audio_url": url, "cover": cover_url, "uploaded_by": user["user_id"],
           "sample": False, "created_at": now_iso()}
    await db.songs.insert_one(doc)
    return song_view(doc)


_track_cache: dict = {}


@api.get("/bgm")
async def list_bgm(user=Depends(current_user)):
    return await db.bgm.find({"deleted": {"$ne": True}}, {"_id": 0}).sort("created_at", -1).to_list(200)


@api.post("/dev/bgm")
async def dev_add_bgm(name: str = Form(...), audio: UploadFile = File(...), user=Depends(current_user)):
    require_developer(user)
    if not name.strip():
        raise HTTPException(400, "BGM name daalo")
    url = await save_upload(audio, "bgm", user["user_id"], "audio/")
    doc = {"bgm_id": uuid.uuid4().hex, "name": name.strip()[:40], "audio_url": url, "created_at": now_iso()}
    await db.bgm.insert_one(doc)
    doc.pop("_id", None)
    return doc


@api.delete("/dev/bgm/{bgm_id}")
async def dev_delete_bgm(bgm_id: str, user=Depends(current_user)):
    require_developer(user)
    res = await db.bgm.update_one({"bgm_id": bgm_id}, {"$set": {"deleted": True}})
    if not res.matched_count:
        raise HTTPException(404, "BGM not found")
    return {"ok": True}


@api.get("/songs/{song_id}/audio")
async def song_audio(song_id: str, user=Depends(current_user)):
    s = await db.songs.find_one({"song_id": song_id, "deleted": {"$ne": True}}, {"_id": 0})
    if not s:
        raise HTTPException(404, "Song not found")
    u = s.get("audio_url") or ""
    if u.startswith("/api/files/"):
        data, ctype = await asyncio.to_thread(get_object, u[len("/api/files/"):])
    else:
        if u not in _track_cache:
            r = await asyncio.to_thread(requests.get, u, timeout=60)
            if r.status_code != 200:
                raise HTTPException(502, "Track download failed")
            if len(_track_cache) >= 4:
                _track_cache.clear()
            _track_cache[u] = (r.content, r.headers.get("content-type", "audio/mpeg"))
        data, ctype = _track_cache[u]
    return Response(content=data, media_type=ctype or "audio/mpeg", headers={"Cache-Control": "private, max-age=86400"})


@api.delete("/songs/{song_id}")
async def delete_song(song_id: str, user=Depends(current_user)):
    require_staff(user)
    await db.songs.update_one({"song_id": song_id}, {"$set": {"deleted": True}})
    return {"ok": True}


# ---------------- covers ----------------
@api.get("/covers")
async def list_covers(user_id: Optional[str] = None, drafts: bool = False, mine: bool = False, user=Depends(current_user)):
    q = {"deleted": {"$ne": True}, "draft": {"$ne": True}}
    if user_id:
        q["user_id"] = user_id
    if drafts:
        q.update({"user_id": user["user_id"], "draft": True})
    if mine:
        q = {"deleted": {"$ne": True}, "user_id": user["user_id"]}
    docs = await db.covers.find(q, {"_id": 0}).sort("created_at", -1).limit(100).to_list(100)
    return await cover_views(docs, user)


async def cover_views(docs: list, user: dict) -> list:
    m = await users_by_ids([d["user_id"] for d in docs] + [d.get("partner_id") for d in docs])
    return [{**d, "likes": len(d.get("liked_by", [])), "liked": user["user_id"] in d.get("liked_by", []), "liked_by": None,
             "user": public_user(m.get(d["user_id"])), "partner": public_user(m.get(d.get("partner_id")))} for d in docs]


@api.get("/duets")
async def open_duets(user=Depends(current_user)):
    docs = await db.covers.find({"kind": "duet_open", "deleted": {"$ne": True}}, {"_id": 0}).sort("created_at", -1).limit(100).to_list(100)
    return await cover_views(docs, user)


@api.get("/covers/{cover_id}")
async def get_cover(cover_id: str, user=Depends(current_user)):
    d = await db.covers.find_one({"cover_id": cover_id, "deleted": {"$ne": True}}, {"_id": 0})
    if not d or (d.get("draft") and d["user_id"] != user["user_id"]):
        raise HTTPException(404, "Cover not found")
    song = await db.songs.find_one({"song_id": d.get("song_id")}, {"_id": 0}) if d.get("song_id") else None
    await db.covers.update_one({"cover_id": cover_id}, {"$inc": {"plays": 1}})
    owner = await db.users.find_one({"user_id": d["user_id"]}, {"_id": 0, "city": 1}) or {}
    city = owner.get("city") or ""
    pool = await db.covers.find({"deleted": {"$ne": True}, "draft": {"$ne": True}}, {"_id": 0, "cover_id": 1, "user_id": 1, "liked_by": 1, "gift_coins": 1}).to_list(5000)
    if city:
        same = {u["user_id"] for u in await db.users.find({"city": city}, {"_id": 0, "user_id": 1}).to_list(5000)}
        pool = [p for p in pool if p["user_id"] in same]
    pool.sort(key=lambda p: -(p.get("gift_coins", 0) + 10 * len(p.get("liked_by", []))))
    rank = next((i + 1 for i, p in enumerate(pool) if p["cover_id"] == cover_id), None)
    gifts = await db.cover_gifts.find({"cover_id": cover_id}, {"_id": 0}).sort("ts", -1).limit(20).to_list(20)
    following = bool(await db.follows.find_one({"follower_id": user["user_id"], "following_id": d["user_id"]}))
    return {**(await cover_views([d], user))[0], "song": song_view(song) if song else None, "plays": d.get("plays", 0) + 1,
            "rank": rank, "rank_label": f"{city or 'Hot'} No. {rank}" if rank else "", "city": city,
            "gifts": gifts[::-1], "is_following": following}


class CoverGiftIn(BaseModel):
    gift_id: str
    count: int = Field(default=1, ge=1, le=9999)


@api.post("/covers/{cover_id}/gift")
async def gift_cover(cover_id: str, body: CoverGiftIn, user=Depends(current_user)):
    c = await db.covers.find_one({"cover_id": cover_id, "deleted": {"$ne": True}}, {"_id": 0})
    if not c:
        raise HTTPException(404, "Cover not found")
    gift = await find_gift(body.gift_id)
    if not gift or gift.get("lucky"):
        raise HTTPException(400, "Invalid gift")
    target = await db.users.find_one({"user_id": c["user_id"]}, {"_id": 0})
    total = gift["price"] * body.count
    q = {"user_id": user["user_id"]} if user["role"] == "owner" else {"user_id": user["user_id"], "coins": {"$gte": total}}
    inc = {"exp": total} if user["role"] == "owner" else {"coins": -total, "exp": total}
    if not await db.users.find_one_and_update(q, {"$inc": inc}):
        raise HTTPException(400, "Not enough coins")
    await db.users.update_one({"user_id": c["user_id"]}, {"$inc": {"charm": total, "diamonds": gift_diamonds(total)}})
    await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": c["user_id"], "kind": "gift_in", "diamonds": gift_diamonds(total), "coins": 0,
                                     "note": f"{gift['name']} x{body.count} from {user['name']} (cover)", "ts": now_ts()})
    await db.gift_logs.insert_one({"from_id": user["user_id"], "to_id": c["user_id"], "total": total, "room_id": None, "cover_id": cover_id, "ts": now_ts(),
                                   "gift_id": gift["id"], "count": body.count, "gift": {k: gift.get(k) for k in ("id", "name", "price", "icon", "image", "color", "anim", "fx")}})
    entry = {"id": uuid.uuid4().hex, "cover_id": cover_id, "from": public_user(user), "to_name": target.get("name") if target else "",
             "gift": {k: v for k, v in gift.items() if k != "return_pct"}, "count": body.count, "total": total, "ts": now_ts()}
    await db.cover_gifts.insert_one({**entry})
    await db.covers.update_one({"cover_id": cover_id}, {"$inc": {"gift_coins": total, "gifts_count": body.count}})
    if c["user_id"] != user["user_id"]:
        await notify_user(c["user_id"], "gift", f"sent {gift['name']} x{body.count} to your song \"{c['title']}\"", user, cover_id)
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "coins": 1})
    return {"ok": True, "coins": me.get("coins", 0), "gift": entry, "gift_coins": c.get("gift_coins", 0) + total, "gifts_count": c.get("gifts_count", 0) + body.count}


@api.post("/covers/{cover_id}/share")
async def share_cover(cover_id: str, user=Depends(current_user)):
    res = await db.covers.find_one_and_update({"cover_id": cover_id}, {"$inc": {"shares": 1}}, projection={"shares": 1})
    if not res:
        raise HTTPException(404, "Cover not found")
    return {"shares": res.get("shares", 0) + 1}


@api.post("/covers")
async def create_cover(title: str = Form(...), draft: bool = Form(False), song_id: str = Form(""), duration: float = Form(0),
                       kind: str = Form("solo"), duet_of: str = Form(""), audio: UploadFile = File(...),
                       stem: Optional[UploadFile] = File(None), user=Depends(current_user)):
    if kind not in ("solo", "duet_open", "duet"):
        raise HTTPException(400, "Invalid kind")
    extra = {"kind": kind}
    opener = None
    if kind == "duet":
        opener = await db.covers.find_one({"cover_id": duet_of, "kind": "duet_open", "deleted": {"$ne": True}}, {"_id": 0})
        if not opener:
            raise HTTPException(404, "Duet not found")
        if opener["user_id"] == user["user_id"]:
            raise HTTPException(400, "You cannot join your own duet")
        song_id = opener.get("song_id", "")
        extra.update({"duet_of": duet_of, "partner_id": opener["user_id"]})
    song = await db.songs.find_one({"song_id": song_id}, {"_id": 0}) if song_id else None
    if kind == "duet_open":
        if not song or stem is None:
            raise HTTPException(400, "Duet needs a song and voice stem")
        draft = False
        extra.update({"stem_url": await save_upload(stem, "stems", user["user_id"], "audio/"), "duet_joins": 0})
    url = await save_upload(audio, "covers", user["user_id"], "audio/")
    doc = {"cover_id": uuid.uuid4().hex, "user_id": user["user_id"], "title": title.strip()[:80] or "My Cover", "draft": draft,
           "audio_url": url, "liked_by": [], "comments_count": 0, "plays": 0, "created_at": now_iso(),
           "song_id": song["song_id"] if song else "", "artist": song.get("artist", "") if song else "",
           "art": song.get("cover", "") if song else "", "duration": round(max(0.0, min(duration, 3600.0)), 1), **extra}
    await db.covers.insert_one(doc)
    doc.pop("_id", None)
    await add_active(user["user_id"], 10)
    if opener:
        await db.covers.update_one({"cover_id": duet_of}, {"$inc": {"duet_joins": 1}})
        if user.get("cp_partner_id") == opener["user_id"] and not draft:
            await cp_add(user["user_id"], opener["user_id"], "duet", CP_DAILY_CAPS["duet"])
        await notify_user(opener["user_id"], "duet", f"joined your duet \"{opener['title']}\"", user, doc["cover_id"])
    return {**doc, "likes": 0, "liked": False, "liked_by": None, "user": public_user(user)}


@api.post("/covers/{cover_id}/like")
async def like_cover(cover_id: str, user=Depends(current_user)):
    c = await db.covers.find_one({"cover_id": cover_id}, {"_id": 0})
    if not c:
        raise HTTPException(404, "Cover not found")
    liked = user["user_id"] in c.get("liked_by", [])
    op = "$pull" if liked else "$addToSet"
    await db.covers.update_one({"cover_id": cover_id}, {op: {"liked_by": user["user_id"]}})
    if not liked:
        await notify_user(c["user_id"], "like", f"liked your song \"{c['title']}\"", user, cover_id)
    return {"liked": not liked, "likes": len(c.get("liked_by", [])) + (-1 if liked else 1)}


# ---------------- inbox / DMs ----------------
class DMIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


@api.post("/dm/{other_id}/media")
async def dm_media(other_id: str, kind: str = Form(...), file: UploadFile = File(...), user=Depends(current_user)):
    if user.get("muted"):
        raise HTTPException(403, "Your ID is muted")
    if kind not in ("image", "audio") or not await db.users.find_one({"user_id": other_id}):
        raise HTTPException(400, "Invalid media")
    if (await chat_settings(user["user_id"], other_id))["blocked"] or (await chat_settings(other_id, user["user_id"]))["blocked"]:
        raise HTTPException(403, "You can't message this user")
    url = await save_upload(file, "dm", user["user_id"], f"{kind}/")
    doc = {"id": uuid.uuid4().hex, "conv_id": "__".join(sorted([user["user_id"], other_id])), "from_id": user["user_id"], "to_id": other_id,
           "text": "📷 Photo" if kind == "image" else "🎤 Voice message", "media_url": url, "media_type": kind, "read": False, "ts": now_ts()}
    await db.dms.insert_one(doc)
    doc.pop("_id", None)
    return doc


class DMIn_(BaseModel):
    text: str = Field(min_length=1, max_length=500)


def conv_id(a: str, b: str) -> str:
    return "__".join(sorted([a, b]))


@api.get("/inbox")
async def inbox(user=Depends(current_user)):
    uid = user["user_id"]
    msgs = await db.dms.find({"$or": [{"from_id": uid}, {"to_id": uid}]}, {"_id": 0}).sort("ts", -1).limit(1000).to_list(1000)
    convs = {}
    for m in msgs:
        other = m["to_id"] if m["from_id"] == uid else m["from_id"]
        c = convs.setdefault(other, {"last": m, "unread": 0})
        if m["to_id"] == uid and not m.get("read"):
            c["unread"] += 1
    us = await users_by_ids(convs.keys())
    sets = {d["other_id"]: d async for d in db.chat_settings.find({"user_id": uid, "other_id": {"$in": list(convs)}}, {"_id": 0})}
    out = []
    for o, c in convs.items():
        if o not in us:
            continue
        st = sets.get(o, {})
        if c["last"]["ts"] <= st.get("cleared_at", 0):
            continue
        txt = c["last"]["text"]
        out.append({"user": public_user(us.get(o)), "last_text": "🎤 Room invite" if txt.startswith("[[room:") else txt, "ts": c["last"]["ts"],
                    "unread": 0 if st.get("muted") else c["unread"], "muted": bool(st.get("muted")), "pinned": bool(st.get("pinned")), "remark": st.get("remark", "")})
    out.sort(key=lambda x: (not x["pinned"], -x["ts"]))
    return out


CHAT_SET_FIELDS = {"remark": "", "pinned": False, "muted": False, "blocked": False, "block_calls": False, "bg": "", "cleared_at": 0, "auto_translate": False, "translate_lang": "English"}


async def chat_settings(uid: str, other: str) -> dict:
    d = await db.chat_settings.find_one({"user_id": uid, "other_id": other}, {"_id": 0}) or {}
    return {k: d.get(k, v) for k, v in CHAT_SET_FIELDS.items()}


class ChatSettingsIn(BaseModel):
    remark: Optional[str] = None
    pinned: Optional[bool] = None
    muted: Optional[bool] = None
    blocked: Optional[bool] = None
    block_calls: Optional[bool] = None
    bg: Optional[str] = None
    auto_translate: Optional[bool] = None
    translate_lang: Optional[str] = None


class PrivacyIn(BaseModel):
    stealth: Optional[bool] = None
    online_status: Optional[bool] = None
    hide_wealth: Optional[bool] = None
    hide_noble: Optional[bool] = None
    private_message: Optional[str] = None
    accept_calls: Optional[bool] = None
    show_follows: Optional[bool] = None
    notif_off: Optional[list[str]] = None


@api.get("/me/privacy")
async def get_privacy(user=Depends(current_user)):
    u = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0})
    return {**privacy_of(u), "is_vip": is_vip(u), "has_password": bool(u.get("password_hash")), "email": u.get("email", ""), "phone": u.get("phone", "")}


@api.put("/me/privacy")
async def put_privacy(body: PrivacyIn, user=Depends(current_user)):
    upd = {k: v for k, v in body.model_dump().items() if v is not None}
    if any(upd.get(k) for k in PRIVACY_VIP) and not is_vip(user):
        raise HTTPException(403, "This option is only for VIP members")
    if "private_message" in upd and upd["private_message"] not in ("everyone", "following", "nobody"):
        raise HTTPException(400, "Invalid option")
    await db.users.update_one({"user_id": user["user_id"]}, {"$set": {f"privacy.{k}": v for k, v in upd.items()}})
    u = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0})
    return {**privacy_of(u), "is_vip": is_vip(u), "has_password": bool(u.get("password_hash")), "email": u.get("email", ""), "phone": u.get("phone", "")}


class PasswordIn(BaseModel):
    current: str = ""
    new: str


@api.post("/auth/password")
async def set_password(body: PasswordIn, user=Depends(current_user)):
    u = await db.users.find_one({"user_id": user["user_id"]})
    if len(body.new) < 6:
        raise HTTPException(400, "Password must be at least 6 characters")
    if u.get("password_hash") and not verify_password(body.current, u["password_hash"]):
        raise HTTPException(400, "Current password is wrong")
    await db.users.update_one({"user_id": user["user_id"]}, {"$set": {"password_hash": hash_password(body.new)}})
    return {"ok": True}


@api.get("/me/blocked")
async def my_blocked(user=Depends(current_user)):
    ids = [d["other_id"] async for d in db.chat_settings.find({"user_id": user["user_id"], "blocked": True}, {"_id": 0, "other_id": 1})]
    us = await users_by_ids(ids)
    return [public_user(us[i]) for i in ids if i in us]


class FeedbackIn(BaseModel):
    text: str
    kind: str = "suggestion"


@api.post("/feedback")
async def feedback(body: FeedbackIn, user=Depends(current_user)):
    if not body.text.strip():
        raise HTTPException(400, "Please write your feedback")
    await db.feedback.insert_one({"id": uuid.uuid4().hex, "user_id": user["user_id"], "kind": body.kind[:30], "text": body.text.strip()[:2000], "ts": now_ts()})
    async for o in db.users.find({"role": "owner"}, {"_id": 0, "user_id": 1}):
        await notify_user(o["user_id"], "feedback", f"sent feedback ({body.kind[:30]}) · ID {user.get('display_id')}: {body.text.strip()[:500]}", user)
    return {"ok": True}


@api.get("/chat-settings/{other_id}")
async def get_chat_settings(other_id: str, user=Depends(current_user)):
    other = await db.users.find_one({"user_id": other_id}, {"_id": 0, "password_hash": 0})
    if not other:
        raise HTTPException(404, "User not found")
    return {"user": public_user(other), **await chat_settings(user["user_id"], other_id)}


@api.put("/chat-settings/{other_id}")
async def put_chat_settings(other_id: str, body: ChatSettingsIn, user=Depends(current_user)):
    upd = {k: v for k, v in body.model_dump().items() if v is not None}
    if "remark" in upd:
        upd["remark"] = upd["remark"].strip()[:30]
    await db.chat_settings.update_one({"user_id": user["user_id"], "other_id": other_id}, {"$set": upd}, upsert=True)
    return await chat_settings(user["user_id"], other_id)


@api.post("/chat-settings/{other_id}/clear")
async def clear_chat(other_id: str, user=Depends(current_user)):
    await db.chat_settings.update_one({"user_id": user["user_id"], "other_id": other_id}, {"$set": {"cleared_at": now_ts()}}, upsert=True)
    return {"ok": True}


@api.get("/dm/{other_id}/search")
async def dm_search(other_id: str, q: str = Query(..., min_length=1), user=Depends(current_user)):
    st = await chat_settings(user["user_id"], other_id)
    rx = {"$regex": re.escape(q.strip()), "$options": "i"}
    msgs = await db.dms.find({"conv_id": conv_id(user["user_id"], other_id), "text": rx, "ts": {"$gt": st["cleared_at"]}}, {"_id": 0}).sort("ts", -1).limit(100).to_list(100)
    return msgs


class ReportIn(BaseModel):
    target_id: str
    reason: str
    detail: str = ""


@api.post("/reports")
async def create_report(body: ReportIn, user=Depends(current_user)):
    await db.reports.insert_one({"id": uuid.uuid4().hex, "from_id": user["user_id"], "target_id": body.target_id, "reason": body.reason[:60],
                                 "detail": body.detail[:500], "status": "open", "ts": now_ts()})
    return {"ok": True}


class TranslateIn(BaseModel):
    text: str
    lang: str = "English"


@api.post("/translate")
async def translate(body: TranslateIn, user=Depends(current_user)):
    from emergentintegrations.llm.chat import LlmChat, UserMessage, TextDelta, StreamDone
    text = body.text.strip()[:1000]
    if not text:
        raise HTTPException(400, "Nothing to translate")
    cached = await db.translations.find_one({"text": text, "lang": body.lang}, {"_id": 0})
    if cached:
        return {"text": cached["out"]}
    chat = LlmChat(api_key=os.environ.get("TRANSLATE_LLM_KEY") or os.environ["EMERGENT_LLM_KEY"], session_id=f"tr_{uuid.uuid4().hex[:8]}",
                   system_message=f"You translate chat messages into {body.lang}. Reply with only the translated text, no quotes or notes. Keep emojis.").with_model("gemini", "gemini-3.5-flash")
    out = ""
    try:
        async for ev in chat.stream_message(UserMessage(text=text)):
            if isinstance(ev, TextDelta):
                out += ev.content
            elif isinstance(ev, StreamDone):
                break
    except Exception:
        raise HTTPException(502, "Translation failed, try again")
    out = out.strip()
    await db.translations.insert_one({"text": text, "lang": body.lang, "out": out, "ts": now_ts()})
    return {"text": out}


@api.get("/dm/{other_id}")
async def dm_thread(other_id: str, user=Depends(current_user)):
    cid = conv_id(user["user_id"], other_id)
    st = await chat_settings(user["user_id"], other_id)
    msgs = await db.dms.find({"conv_id": cid, "ts": {"$gt": st["cleared_at"]}}, {"_id": 0}).sort("ts", -1).limit(200).to_list(200)
    await db.dms.update_many({"conv_id": cid, "to_id": user["user_id"], "read": False}, {"$set": {"read": True}})
    other = await db.users.find_one({"user_id": other_id}, {"_id": 0, "password_hash": 0})
    return {"user": public_user(other), "messages": list(reversed(msgs)), "settings": st, "blocked_me": (await chat_settings(other_id, user["user_id"]))["blocked"]}


@api.post("/dm/{other_id}")
async def dm_send(other_id: str, body: DMIn, user=Depends(current_user)):
    await abuse_guard(user, body.text)
    if user.get("muted"):
        raise HTTPException(403, "Your ID is muted")
    if not await db.users.find_one({"user_id": other_id}):
        raise HTTPException(404, "User not found")
    if (await chat_settings(user["user_id"], other_id))["blocked"]:
        raise HTTPException(400, "You blocked this user. Unblock to send messages")
    if (await chat_settings(other_id, user["user_id"]))["blocked"]:
        raise HTTPException(403, "You can't message this user")
    tgt = await db.users.find_one({"user_id": other_id}, {"_id": 0, "privacy": 1})
    pm = privacy_of(tgt)["private_message"]
    if user["role"] != "owner" and (pm == "nobody" or (pm == "following" and not await db.follows.find_one({"follower_id": other_id, "following_id": user["user_id"]}))):
        raise HTTPException(403, "This user only accepts messages from people they follow" if pm == "following" else "This user has turned off private messages")
    doc = {"id": uuid.uuid4().hex, "conv_id": conv_id(user["user_id"], other_id), "from_id": user["user_id"],
           "to_id": other_id, "text": body.text.strip(), "read": False, "ts": now_ts()}
    await db.dms.insert_one(doc)
    ai_recheck(body.text, "dms", {"id": doc["id"]}, None, user["user_id"])
    doc.pop("_id", None)
    if user.get("cp_partner_id") == other_id:
        await cp_add(user["user_id"], other_id, "chat", CP_DAILY_CAPS["chat"])
    return doc


# ---------------- couple (CP) ----------------
CP_LEVELS = [3000, 8000, 15000, 30000, 50000, 80000, 110000, 150000, 200000, 400000, 600000, 800000, 1_000_000, 1_200_000, 1_500_000,
             1_800_000, 2_100_000, 2_500_000, 3_000_000, 3_500_000, 4_000_000, 4_500_000, 5_000_000, 5_500_000, 6_000_000, 6_500_000, 7_000_000,
             8_000_000, 9_000_000, 10_000_000, 12_000_000, 14_000_000, 16_000_000, 18_000_000, 20_000_000, 24_000_000, 28_000_000, 32_000_000,
             36_000_000, 40_000_000]
CP_DAILY_CAPS = {"gift": 150, "chat": 50, "duet": 150}


async def cp_add(a: str, b: str, kind: str, amount: int) -> int:
    pair, day, cap = conv_id(a, b), ist_day(), CP_DAILY_CAPS[kind]
    await db.cp_daily.update_one({"pair": pair, "day": day}, {"$setOnInsert": {k: 0 for k in CP_DAILY_CAPS}}, upsert=True)
    await db.cp_daily.update_one({"pair": pair, "day": day, kind: {"$exists": False}}, {"$set": {kind: 0}})
    doc = await db.cp_daily.find_one({"pair": pair, "day": day}, {"_id": 0})
    used = doc.get(kind, 0)
    add = max(0, min(cap - used, amount))
    if not add:
        return 0
    res = await db.cp_daily.update_one({"pair": pair, "day": day, kind: used}, {"$inc": {kind: add}})
    if not res.modified_count:
        return 0
    await db.users.update_many({"user_id": {"$in": [a, b]}}, {"$inc": {"cp_points": add}})
    await db.couples.update_one({"users": sorted([a, b]), "status": "active"}, {"$inc": {"points": add}})
    await cp_check_rewards(a, b)
    return add


def cp_level(points: int) -> int:
    return sum(1 for x in CP_LEVELS if points >= x)


def cp_progress(points: int) -> dict:
    lv = cp_level(points)
    nxt = CP_LEVELS[lv] if lv < len(CP_LEVELS) else None
    return {"level": lv, "points": points, "next_required": nxt, "need": max(0, nxt - points) if nxt else 0, "max_level": len(CP_LEVELS)}


@api.get("/cp/guide")
async def cp_guide(user=Depends(current_user)):
    today = {}
    if user.get("cp_partner_id"):
        today = await db.cp_daily.find_one({"pair": conv_id(user["user_id"], user["cp_partner_id"]), "day": ist_day()}, {"_id": 0}) or {}
    return {"levels": [{"level": i + 1, "required": x} for i, x in enumerate(CP_LEVELS)], "caps": CP_DAILY_CAPS,
            "today": {k: today.get(k, 0) for k in CP_DAILY_CAPS}}


async def cp_view(uid: str) -> dict:
    await cp_break_expire(uid)
    me = await db.users.find_one({"user_id": uid}, {"_id": 0, "user_id": 1, "cp_partner_id": 1, "cp_since": 1, "cp_points": 1, "cp_hidden": 1})
    reqs = await db.couple_requests.find({"status": "pending", "$or": [{"from_id": uid}, {"to_id": uid}]}, {"_id": 0}).sort("ts", -1).to_list(100)
    pid = (me or {}).get("cp_partner_id")
    us = await users_by_ids([r["from_id"] for r in reqs] + [r["to_id"] for r in reqs] + [pid])
    return {"partner": public_user(us.get(pid)) if pid else None, "since": (me or {}).get("cp_since"), "cp": cp_progress((me or {}).get("cp_points", 0)) if pid else None,
            "incoming": [{**r, "user": public_user(us.get(r["from_id"]))} for r in reqs if r["to_id"] == uid],
            "outgoing": [{**r, "user": public_user(us.get(r["to_id"]))} for r in reqs if r["from_id"] == uid],
            "hidden": bool((me or {}).get("cp_hidden")),
            "break_request": await db.cp_breaks.find_one({"pair": conv_id(uid, pid), "status": "pending"}, {"_id": 0}) if pid else None}


@api.get("/cp/me")
async def cp_me(user=Depends(current_user)):
    return await cp_view(user["user_id"])


@api.get("/cp/user/{user_id}")
async def cp_of_user(user_id: str, user=Depends(current_user)):
    u = await db.users.find_one({"user_id": user_id}, {"_id": 0, "user_id": 1, "cp_partner_id": 1, "cp_since": 1, "cp_points": 1, "cp_hidden": 1})
    if not u:
        raise HTTPException(404, "User not found")
    await cp_break_expire(user_id)
    u = await db.users.find_one({"user_id": user_id}, {"_id": 0, "user_id": 1, "cp_partner_id": 1, "cp_since": 1, "cp_points": 1, "cp_hidden": 1})
    own = user["user_id"] in (user_id, u.get("cp_partner_id"))
    if not own and await cp_pair_hidden(user_id, u.get("cp_partner_id")):
        pend = await db.couple_requests.find_one({"status": "pending", "$or": [{"from_id": user["user_id"], "to_id": user_id}, {"from_id": user_id, "to_id": user["user_id"]}]}, {"_id": 0})
        return {"partner": None, "since": None, "pending": pend, "cp": None, "hidden": True}
    p = await db.users.find_one({"user_id": u.get("cp_partner_id")}, {"_id": 0, "password_hash": 0}) if u.get("cp_partner_id") else None
    pend = await db.couple_requests.find_one({"status": "pending", "$or": [{"from_id": user["user_id"], "to_id": user_id}, {"from_id": user_id, "to_id": user["user_id"]}]}, {"_id": 0})
    brk = await db.cp_breaks.find_one({"pair": conv_id(user_id, u["cp_partner_id"]), "status": "pending"}, {"_id": 0}) if p and own else None
    return {"partner": public_user(p), "since": u.get("cp_since"), "pending": pend, "cp": cp_progress(u.get("cp_points", 0)) if p else None,
            "hidden": bool(u.get("cp_hidden")), "break_request": brk}


@api.post("/cp/request/{user_id}")
async def cp_request(user_id: str, user=Depends(current_user)):
    uid = user["user_id"]
    if user_id == uid:
        raise HTTPException(400, "You cannot send a CP request to yourself")
    other = await db.users.find_one({"user_id": user_id}, {"_id": 0, "user_id": 1, "cp_partner_id": 1})
    if not other:
        raise HTTPException(404, "User not found")
    me = await db.users.find_one({"user_id": uid}, {"_id": 0, "user_id": 1, "cp_partner_id": 1})
    if me.get("cp_partner_id"):
        raise HTTPException(400, "You already have a Couple")
    if other.get("cp_partner_id"):
        raise HTTPException(400, "This user already has a Couple")
    if await db.couple_requests.find_one({"status": "pending", "$or": [{"from_id": uid, "to_id": user_id}, {"from_id": user_id, "to_id": uid}]}):
        raise HTTPException(400, "Request is already pending")
    doc = {"id": uuid.uuid4().hex, "from_id": uid, "to_id": user_id, "pair": conv_id(uid, user_id), "status": "pending", "ts": now_ts()}
    try:
        await db.couple_requests.insert_one(doc)
    except DuplicateKeyError:
        raise HTTPException(400, "Request is already pending")
    doc.pop("_id", None)
    await notify_user(user_id, "cp", "sent you a Couple (CP) request 💞", user, doc["id"])
    return doc


@api.post("/cp/{req_id}/{action}")
async def cp_action(req_id: str, action: str, user=Depends(current_user)):
    uid = user["user_id"]
    r = await db.couple_requests.find_one({"id": req_id, "status": "pending"}, {"_id": 0})
    if not r or action not in ("accept", "reject", "cancel"):
        raise HTTPException(404, "Request not found")
    if action == "cancel" and r["from_id"] != uid or action != "cancel" and r["to_id"] != uid:
        raise HTTPException(403, "Not allowed")
    if action == "accept":
        for x in (r["from_id"], r["to_id"]):
            res = await db.users.update_one({"user_id": x, "cp_partner_id": {"$in": [None, ""]}}, {"$set": {"cp_partner_id": "__lock__"}})
            if not res.modified_count:
                await db.users.update_many({"user_id": {"$in": [r["from_id"], r["to_id"]]}, "cp_partner_id": "__lock__"}, {"$unset": {"cp_partner_id": ""}})
                raise HTTPException(400, "One of you already has a Couple")
        t = now_ts()
        await db.users.update_one({"user_id": r["from_id"]}, {"$set": {"cp_partner_id": r["to_id"], "cp_since": t}})
        await db.users.update_one({"user_id": r["to_id"]}, {"$set": {"cp_partner_id": r["from_id"], "cp_since": t}})
        await db.couple_requests.update_many({"status": "pending", "id": {"$ne": req_id}, "$or": [{"from_id": {"$in": [r["from_id"], r["to_id"]]}}, {"to_id": {"$in": [r["from_id"], r["to_id"]]}}]},
                                             {"$set": {"status": "cancelled", "updated_at": t}})
        await db.couples.insert_one({"id": uuid.uuid4().hex, "users": sorted([r["from_id"], r["to_id"]]), "status": "active", "since": t})
        await notify_user(r["from_id"], "cp", "accepted your Couple request 💖", user, req_id)
    status = {"accept": "accepted", "reject": "rejected", "cancel": "cancelled"}[action]
    await db.couple_requests.update_one({"id": req_id}, {"$set": {"status": status, "updated_at": now_ts()}})
    if action == "reject":
        await notify_user(r["from_id"], "cp", "rejected your Couple request", user, req_id)
    return await cp_view(uid)


@api.post("/cp/unpair")
async def cp_unpair(user=Depends(current_user)):
    uid = user["user_id"]
    me = await db.users.find_one({"user_id": uid}, {"_id": 0, "user_id": 1, "cp_partner_id": 1})
    pid = (me or {}).get("cp_partner_id")
    if not pid:
        raise HTTPException(400, "You do not have a Couple")
    pair = conv_id(uid, pid)
    if not await db.cp_breaks.find_one({"pair": pair, "status": "pending"}):
        await db.cp_breaks.insert_one({"id": uuid.uuid4().hex, "pair": pair, "from_id": uid, "to_id": pid, "status": "pending", "ts": now_ts()})
        await notify_user(pid, "cp", "wants to break your CP 💔 Accept within 72 hours, otherwise it breaks automatically", user)
    return await cp_view(uid)


CP_BREAK_TTL = 72 * 3600


async def cp_do_break(a: str, b: str, by: str):
    await db.users.update_many({"user_id": {"$in": [a, b]}, "cp_partner_id": {"$in": [a, b]}}, {"$unset": {"cp_partner_id": "", "cp_since": "", "cp_points": "", "cp_hidden": ""}})
    await db.couples.update_one({"users": sorted([a, b]), "status": "active"}, {"$set": {"status": "unpaired", "ended_at": now_ts(), "ended_by": by}})


async def cp_break_expire(uid: str):
    async for r in db.cp_breaks.find({"status": "pending", "ts": {"$lte": now_ts() - CP_BREAK_TTL}, "$or": [{"from_id": uid}, {"to_id": uid}]}, {"_id": 0}):
        if (await db.cp_breaks.update_one({"id": r["id"], "status": "pending"}, {"$set": {"status": "auto"}})).modified_count:
            await cp_do_break(r["from_id"], r["to_id"], r["from_id"])


@api.post("/cp-break/{action}")
async def cp_break_action(action: str, user=Depends(current_user)):
    uid = user["user_id"]
    pid = user.get("cp_partner_id")
    r = await db.cp_breaks.find_one({"pair": conv_id(uid, pid or ""), "status": "pending"}, {"_id": 0}) if pid else None
    if not r or action not in ("accept", "reject", "cancel"):
        raise HTTPException(404, "No break request")
    if (action == "cancel") != (r["from_id"] == uid):
        raise HTTPException(403, "Not allowed")
    await db.cp_breaks.update_one({"id": r["id"]}, {"$set": {"status": {"accept": "accepted", "reject": "rejected", "cancel": "cancelled"}[action], "updated_at": now_ts()}})
    if action == "accept":
        await cp_do_break(uid, pid, r["from_id"])
        await notify_user(r["from_id"], "cp", "accepted the CP break 💔", user)
    elif action == "reject":
        await notify_user(r["from_id"], "cp", "rejected your CP break request 💞", user)
    return await cp_view(uid)


class CpHideIn(BaseModel):
    hidden: bool


@api.post("/cp/hide")
async def cp_hide(body: CpHideIn, user=Depends(current_user)):
    if not user.get("cp_partner_id"):
        raise HTTPException(400, "You do not have a Couple")
    await db.users.update_one({"user_id": user["user_id"]}, {"$set": {"cp_hidden": body.hidden}})
    return await cp_view(user["user_id"])


class CpCommentIn(BaseModel):
    text: str = Field(min_length=1, max_length=200)


async def cp_pair_hidden(a: str, b: Optional[str]) -> bool:
    return bool(b) and bool(await db.users.find_one({"user_id": {"$in": [a, b]}, "cp_hidden": True}, {"_id": 1}))


async def cp_pair_of(user_id: str, viewer: Optional[dict] = None) -> str:
    u = await db.users.find_one({"user_id": user_id}, {"_id": 0, "cp_partner_id": 1, "cp_hidden": 1})
    if not u or not u.get("cp_partner_id"):
        raise HTTPException(404, "This user has no Couple")
    if viewer and viewer["user_id"] not in (user_id, u["cp_partner_id"]) and await cp_pair_hidden(user_id, u["cp_partner_id"]):
        raise HTTPException(404, "This user has no Couple")
    return conv_id(user_id, u["cp_partner_id"])


@api.get("/cp-comments/{user_id}")
async def cp_comments(user_id: str, user=Depends(current_user)):
    pair = await cp_pair_of(user_id, user)
    docs = await db.cp_comments.find({"pair": pair}, {"_id": 0}).sort("ts", -1).to_list(100)
    return docs


@api.post("/cp-comments/{user_id}")
async def cp_comment_add(user_id: str, body: CpCommentIn, user=Depends(current_user)):
    if user.get("muted"):
        raise HTTPException(403, "Your ID is muted")
    pair = await cp_pair_of(user_id, user)
    doc = {"id": uuid.uuid4().hex, "pair": pair, "user": public_user(user), "text": body.text.strip(), "ts": now_ts()}
    await db.cp_comments.insert_one(doc)
    doc.pop("_id", None)
    for uid in pair.split("__"):
        if uid != user["user_id"]:
            await notify_user(uid, "cp", f"commented on your CP: {doc['text'][:40]}", user)
    return doc


@api.delete("/cp-comments/{comment_id}")
async def cp_comment_del(comment_id: str, user=Depends(current_user)):
    c = await db.cp_comments.find_one({"id": comment_id}, {"_id": 0})
    if not c:
        raise HTTPException(404, "Comment not found")
    if c["user"]["user_id"] != user["user_id"] and user["user_id"] not in c["pair"].split("__") and not is_staff(user):
        raise HTTPException(403, "Not allowed")
    await db.cp_comments.delete_one({"id": comment_id})
    return {"ok": True}


# ---- CP store items + level rewards ----
CP_ITEMS = {"cp_frame": {"id": "cp_frame", "name": "CP Heart Frame", "price": 300000, "image": "/cp/cp_frame.png", "kind": "frame"},
            "cp_bubble": {"id": "cp_bubble", "name": "CP 3D Chat Bubble", "price": 200000, "image": "", "kind": "bubble"}}
CP_ITEM_DAYS = 30
CP_REWARDS = {5: "cp_frame", 10: "ventry1", 15: "cp_frame", 20: "ventry2", 25: "cp_frame", 30: "ventry4", 35: "cp_frame", 40: "ventry3"}


async def grant_cp_item(uid: str, item: str, days: int = CP_ITEM_DAYS):
    u = await db.users.find_one({"user_id": uid}, {"_id": 0})
    if item in CP_ITEMS:
        exp = max((u.get("cp_items") or {}).get(item, 0), now_ts()) + days * 86400
        st = {f"cp_items.{item}": exp}
        if item == "cp_frame":
            st["equipped.frame"] = {"item_id": "cp_frame", "url": CP_ITEMS[item]["image"]}
        else:
            st["bubble"] = "cp"
        await db.users.update_one({"user_id": uid}, {"$set": st})
    else:
        exp = max((u.get("video_entries") or {}).get(item, 0), now_ts()) + days * 86400
        st = {f"video_entries.{item}": exp}
        if not active_video_entry(u):
            st["video_entry_on"] = item
        await db.users.update_one({"user_id": uid}, {"$set": st})


async def cp_check_rewards(a: str, b: str):
    u = await db.users.find_one({"user_id": a}, {"_id": 0, "cp_points": 1})
    lv = cp_level((u or {}).get("cp_points", 0))
    couple = await db.couples.find_one({"users": sorted([a, b]), "status": "active"}, {"_id": 0})
    if not couple:
        return
    done = set(couple.get("rewarded", []))
    for level, item in CP_REWARDS.items():
        if level <= lv and level not in done:
            res = await db.couples.update_one({"id": couple["id"], "rewarded": {"$ne": level}}, {"$push": {"rewarded": level}})
            if res.modified_count:
                name = CP_ITEMS[item]["name"] if item in CP_ITEMS else next(v["name"] for v in VIDEO_ENTRIES if v["id"] == item) + " entry effect"
                for uid in (a, b):
                    await grant_cp_item(uid, item)
                    await notify_user(uid, "cp", f"CP Level {level} reward unlocked: {name} (30 days) 🎁", None)


@api.get("/cp/store")
async def cp_store(user=Depends(current_user)):
    owned = user.get("cp_items") or {}
    eq = (user.get("equipped") or {}).get("frame") or {}
    return {"items": [{**v, "days": CP_ITEM_DAYS, "expires_at": owned.get(k) if owned.get(k, 0) > now_ts() else None,
                       "equipped": (eq.get("item_id") == "cp_frame") if k == "cp_frame" else user.get("bubble") == "cp"} for k, v in CP_ITEMS.items()],
            "has_cp": bool(user.get("cp_partner_id")), "coins": user.get("coins", 0),
            "rewards": [{"level": lv, "item": it, "name": CP_ITEMS[it]["name"] if it in CP_ITEMS else next(v["name"] for v in VIDEO_ENTRIES if v["id"] == it) + " entry"} for lv, it in CP_REWARDS.items()]}


@api.post("/cp/store/{item}/buy")
async def cp_store_buy(item: str, user=Depends(current_user)):
    it = CP_ITEMS.get(item)
    if not it:
        raise HTTPException(404, "Item not found")
    if not user.get("cp_partner_id"):
        raise HTTPException(400, "Only couples can buy CP items")
    if user["role"] != "owner":
        res = await db.users.update_one({"user_id": user["user_id"], "coins": {"$gte": it["price"]}}, {"$inc": {"coins": -it["price"]}})
        if not res.modified_count:
            raise HTTPException(400, "Not enough coins")
    await grant_cp_item(user["user_id"], item)
    return await cp_store(await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0}))


@api.post("/cp/store/{item}/{action}")
async def cp_store_equip(item: str, action: str, user=Depends(current_user)):
    if item not in CP_ITEMS or action not in ("equip", "unequip"):
        raise HTTPException(404, "Item not found")
    if action == "equip" and not cp_item_alive(user, item):
        raise HTTPException(403, "Buy this item first")
    if item == "cp_frame":
        upd = {"$set": {"equipped.frame": {"item_id": "cp_frame", "url": CP_ITEMS[item]["image"]}}} if action == "equip" else {"$unset": {"equipped.frame": ""}}
    else:
        upd = {"$set": {"bubble": "cp"}} if action == "equip" else {"$unset": {"bubble": ""}}
    await db.users.update_one({"user_id": user["user_id"]}, upd)
    return await cp_store(await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0}))


# ---------------- owner / admin panel ----------------
class RoleIn(BaseModel):
    role: str


class FlagIn(BaseModel):
    value: bool


class CoinsIn(BaseModel):
    amount: int = Field(gt=0, le=10_000_000)


@api.get("/admin/users")
async def admin_users(q: str = "", user=Depends(current_user)):
    require_staff(user)
    import re
    query = {}
    if q.strip():
        rx = {"$regex": re.escape(q.strip()), "$options": "i"}
        query = {"$or": [{"display_id": q.strip()}, {"name": rx}, {"email": rx}]}
    docs = await db.users.find(query, {"_id": 0, "password_hash": 0}).sort("created_at", -1).limit(100).to_list(100)
    return [{**public_user(d), "email": d.get("email"), "coins": d.get("coins", 0), "banned": d.get("banned", False),
             "track_uploader": bool(d.get("track_uploader")), "vip_expires_at": d.get("vip_expires_at")} for d in docs]


async def target_user(uid: str) -> dict:
    t = await db.users.find_one({"user_id": uid}, {"_id": 0, "password_hash": 0})
    if not t:
        raise HTTPException(404, "User not found")
    if t.get("role") == "owner":
        raise HTTPException(400, "Owner account cannot be changed")
    return t


@api.post("/admin/users/{uid}/role")
async def admin_role(uid: str, body: RoleIn, user=Depends(current_user)):
    require_owner(user)
    if body.role not in ("admin", "user"):
        raise HTTPException(400, "Invalid role")
    await target_user(uid)
    op = {"$set": {"role": body.role}}
    if body.role == "user":
        op["$pull"] = {"tags": "official_admin"}
    await db.users.update_one({"user_id": uid}, op)
    return {"ok": True, "role": body.role}


@api.post("/admin/users/{uid}/ban")
async def admin_ban(uid: str, body: FlagIn, user=Depends(current_user)):
    require_staff(user)
    t = await target_user(uid)
    if t.get("role") == "admin" and user["role"] != "owner":
        raise HTTPException(403, "Only owner can ban an admin")
    await db.users.update_one({"user_id": uid}, {"$set": {"banned": body.value}})
    if body.value:
        await db.user_sessions.delete_many({"user_id": uid})
    return {"ok": True, "banned": body.value}


@api.post("/admin/users/{uid}/device-ban")
async def admin_device_ban(uid: str, body: FlagIn, user=Depends(current_user)):
    require_staff(user)
    t = await target_user(uid)
    if t.get("role") in ("owner", "admin") and user["role"] != "owner":
        raise HTTPException(403, "Only owner can device-ban an admin")
    if t.get("role") == "owner":
        raise HTTPException(400, "Owner cannot be banned")
    if body.value:
        devs = await db.devices.find({"user_id": uid}, {"_id": 0, "device_id": 1, "fp": 1}).to_list(200)
        for d in devs:
            await db.device_bans.update_one({"device_id": d["device_id"]}, {"$set": {"fp": d.get("fp"), "user_id": uid, "by": user["user_id"], "ts": now_ts()}}, upsert=True)
        others = await db.devices.distinct("user_id", {"device_id": {"$in": [d["device_id"] for d in devs]}})
        ids = list({uid, *others} - {user["user_id"]})
        await db.users.update_many({"user_id": {"$in": ids}, "role": {"$ne": "owner"}}, {"$set": {"banned": True, "device_banned": True}})
        await db.user_sessions.delete_many({"user_id": {"$in": ids}})
        count = len(devs)
    else:
        await db.device_bans.delete_many({"user_id": uid})
        await db.users.update_one({"user_id": uid}, {"$set": {"banned": False, "device_banned": False}})
        count = 0
    _DEV_BANS["ts"] = 0
    return {"ok": True, "device_banned": body.value, "devices": count}


@api.post("/admin/users/{uid}/vip")
async def admin_vip(uid: str, body: FlagIn, user=Depends(current_user)):
    require_staff(user)
    await target_user(uid)
    upd = {"vip": True, "vip_expires_at": now_ts() + VIP_DAYS * 86400, "vip_reminded": []} if body.value else {"vip": False, "vip_level": 0}
    await db.users.update_one({"user_id": uid}, {"$set": upd})
    return {"ok": True, "vip": body.value}


class VipSendIn(BaseModel):
    level: int = Field(ge=0, le=9)
    days: int = Field(default=30, ge=1, le=3650)


@api.post("/admin/users/{uid}/vip-level")
async def admin_send_vip(uid: str, body: VipSendIn, user=Depends(current_user)):
    require_owner(user)
    t = await target_user(uid)
    if body.level == 0:
        vip_slots = {f"equipped.{k}": "" for k, v in (t.get("equipped") or {}).items() if str((v or {}).get("item_id", "")).startswith("vip")}
        op = {"$set": {"vip": False, "vip_level": 0}, "$unset": {"vip_expires_at": "", **vip_slots}}
        await db.users.update_one({"user_id": uid}, op)
        return {"ok": True}
    upd = {"vip": True, "vip_level": body.level, "vip_expires_at": now_ts() + body.days * 86400, "vip_reminded": [], f"vip_owned.{body.level}": now_ts() + body.days * 86400}
    v = next((x for x in SETTINGS.get("vip_levels", []) if x["level"] == body.level), {})
    for slot in ("frame", "entry", "card"):
        if vip_slot_url(v, body.level, slot):
            upd[f"equipped.{slot}"] = {"item_id": f"vip{body.level}", "url": vip_slot_url(v, body.level, slot)}
    await db.users.update_one({"user_id": uid}, {"$set": upd})
    await official_dm(uid, f"Congratulations {t['name']}! The owner gifted you VIP {body.level} for {body.days} days.")
    await notify_user(uid, "system", f"Owner sent you VIP {body.level} for {body.days} days", user)
    return {"ok": True}


@api.post("/admin/users/{uid}/uploader")
async def admin_uploader(uid: str, body: FlagIn, user=Depends(current_user)):
    require_owner(user)
    await target_user(uid)
    await db.users.update_one({"user_id": uid}, {"$set": {"track_uploader": body.value}})
    if body.value:
        await notify_user(uid, "system", "You are now a Track Uploader. Upload karaoke songs from the Mic tab", user)
    return {"ok": True, "track_uploader": body.value}


class TagIn(BaseModel):
    tag: str
    value: bool


TAG_LABEL = {"official_admin": "Official Admin", "track_uploader": "Track Uploader", "best_singer": "Best Singer"}


@api.post("/admin/users/{uid}/tag")
async def admin_tag(uid: str, body: TagIn, user=Depends(current_user)):
    require_owner(user)
    if body.tag not in TAGS:
        raise HTTPException(400, "Invalid tag")
    await target_user(uid)
    op = {"$addToSet": {"tags": body.tag}} if body.value else {"$pull": {"tags": body.tag}}
    if body.tag == "track_uploader":
        op = {"$set": {"track_uploader": body.value}}
    elif body.tag == "official_admin":
        op = {"$addToSet": {"tags": body.tag}, "$set": {"role": "admin"}} if body.value else {"$pull": {"tags": body.tag}, "$set": {"role": "user"}}
    await db.users.update_one({"user_id": uid}, op)
    if body.value:
        await notify_user(uid, "system", f"Congratulations! You got the {TAG_LABEL[body.tag]} tag", user)
    t = await db.users.find_one({"user_id": uid}, {"_id": 0})
    return {"ok": True, "tags": user_tags(t)}


@api.post("/admin/users/{uid}/coins")
async def admin_coins(uid: str, body: CoinsIn, user=Depends(current_user)):
    require_owner(user)
    await target_user(uid)
    await db.users.update_one({"user_id": uid}, {"$inc": {"coins": body.amount}})
    await db.coin_logs.insert_one({"from_id": user["user_id"], "to_id": uid, "amount": body.amount, "ts": now_ts()})
    return {"ok": True}


# ---------------- rooms ----------------
class RoomIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    mode: str = "chat"
    announcement: str = ""


class RoomPatch(BaseModel):
    name: Optional[str] = None
    mode: Optional[str] = None
    announcement: Optional[str] = None
    locked: Optional[bool] = None
    pin: Optional[str] = None
    no_entry_fx: Optional[bool] = None


class EnterIn(BaseModel):
    pin: Optional[str] = None


SEAT_MAX = 17


class SeatIn(BaseModel):
    index: int = Field(ge=0, lt=SEAT_MAX)


class MicIn(BaseModel):
    on: bool


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=300)


class GiftIn(BaseModel):
    to_user_id: str
    gift_id: str
    count: int = Field(default=1, ge=1, le=9999)


class QueueIn(BaseModel):
    song_id: str


class ScoreIn(BaseModel):
    score: int = Field(ge=0, le=100000)


MODES = ("singing", "chat", "ktv", "battle")
STAGE_MODES = ("singing", "battle")


def empty_seats():
    return [{"index": i, "user_id": None, "mic": False, "locked": False} for i in range(SEAT_COUNT)]


async def get_room(room_id: str) -> dict:
    r = await db.rooms.find_one({"room_id": room_id}, {"_id": 0})
    if not r:
        raise HTTPException(404, "Room not found")
    return r


def is_room_staff(room: dict, user: dict) -> bool:
    return is_staff(user) or room.get("owner_id") == user["user_id"] or user["user_id"] in room.get("admins", [])


def room_role(room: dict, user: dict) -> Optional[str]:
    if room.get("owner_id") == user["user_id"]:
        return "owner"
    if is_staff(user):
        return "official"
    if user["user_id"] in room.get("admins", []):
        return "admin"
    return None


ABUSE_STRIKES, ABUSE_MUTE_SECS = 3, 600


async def add_strike(uid: str) -> bool:
    u = await db.users.find_one_and_update({"user_id": uid}, [{"$set": {"abuse_strikes": {"$cond": [{"$gt": [{"$ifNull": ["$abuse_strike_ts", 0]}, now_ts() - 3600]}, {"$add": [{"$ifNull": ["$abuse_strikes", 0]}, 1]}, 1]}, "abuse_strike_ts": now_ts()}}],
                                           projection={"_id": 0, "abuse_strikes": 1}, return_document=True)
    if u and u.get("abuse_strikes", 0) >= ABUSE_STRIKES:
        await db.users.update_one({"user_id": uid}, {"$set": {"chat_mute_until": now_ts() + ABUSE_MUTE_SECS, "abuse_strikes": 0}})
        await notify_user(uid, "system", f"You have been auto-muted for {ABUSE_MUTE_SECS // 60} minutes for sending abusive messages {ABUSE_STRIKES} times.")
        return True
    return False


async def abuse_guard(user: dict, text: str):
    u = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "chat_mute_until": 1})
    left = int((u or {}).get("chat_mute_until", 0) - now_ts())
    if left > 0:
        raise HTTPException(403, f"You are auto-muted for abusive words. Try again in {left // 60 + 1} min")
    if local_abuse(text):
        muted = await add_strike(user["user_id"])
        raise HTTPException(403 if muted else 400, f"Muted for {ABUSE_MUTE_SECS // 60} minutes for repeated abusive words" if muted else "This message has abusive or vulgar words and was not sent")


def ai_recheck(text: str, coll: str, q: dict, room_id: Optional[str] = None, uid: Optional[str] = None):
    async def run():
        if await text_blocked(text):
            if uid:
                await add_strike(uid)
            await db[coll].delete_many(q)
            if room_id:
                await post_msg(room_id, "remove", "", None, {"ref": q.get("id")})
                await notify(room_id)
    t = asyncio.create_task(run())
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)


async def post_msg(room_id: str, kind: str, text: str, user: Optional[dict] = None, extra: Optional[dict] = None):
    doc = {"id": uuid.uuid4().hex, "room_id": room_id, "type": kind, "text": text, "ts": now_ts(),
           "user": public_user(user) if user else None, **(extra or {})}
    await db.room_messages.insert_one(doc)
    return doc["id"]


async def set_seats(room_id: str, seats: list):
    prev = await db.rooms.find_one_and_update({"room_id": room_id}, {"$set": {"seats": seats}}, projection={"seats": 1})
    before = {x["user_id"] for x in (prev or {}).get("seats", []) if x.get("user_id")}
    after = {x["user_id"] for x in seats if x.get("user_id")}
    changed = before ^ after
    if changed:
        await db.rooms.update_one({"room_id": room_id}, {"$unset": {f"points.{u}": "" for u in changed}})


def place_user(seats: list, idx: int, user_id: str):
    for s in seats:
        if s["user_id"] == user_id:
            s["user_id"], s["mic"] = None, False
    seats[idx]["user_id"] = user_id
    seats[idx]["mic"] = False


_TOP3 = {"ts": 0, "map": {}}


async def top3_today() -> dict:
    if now_ts() - _TOP3["ts"] > 30:
        rows = await db.gift_logs.aggregate([{"$match": {"ts": {"$gte": period_start("today")}, "room_id": {"$ne": None}}},
                                             {"$group": {"_id": "$room_id", "value": {"$sum": "$total"}}}, {"$sort": {"value": -1}}, {"$limit": 3}]).to_list(3)
        _TOP3.update(ts=now_ts(), map={r["_id"]: i + 1 for i, r in enumerate(rows) if r["value"] > 0})
    return _TOP3["map"]


def room_card(r: dict, owners: dict, online: int) -> dict:
    return {"room_id": r["room_id"], "display_id": r["display_id"], "name": r["name"], "mode": r["mode"], "cover": r.get("cover", ""),
            "theme_url": r.get("theme_url"),
            "locked": r.get("locked", False), "heat": r.get("heat", 0), "online": online, "announcement": r.get("announcement", ""),
            "owner": public_user(owners.get(r["owner_id"])), "seated": sum(1 for s in r["seats"] if s["user_id"])}


PINNED_ROOMS = ["729501", "475222"]


@api.get("/rooms")
async def list_rooms(mode: Optional[str] = None, mine: bool = False, user=Depends(current_user)):
    q = {}
    if mode in MODES:
        q["mode"] = mode
    if mine:
        q["owner_id"] = user["user_id"]
    rooms = await db.rooms.find(q, {"_id": 0}).sort("heat", -1).limit(100).to_list(100)
    pins = [] if mine else SETTINGS.get("pinned_rooms", PINNED_ROOMS)
    if pins:
        have = {r["display_id"] for r in rooms}
        rooms += await db.rooms.find({**q, "display_id": {"$in": [p for p in pins if p not in have]}}, {"_id": 0}).to_list(10)
    owners = await users_by_ids([r["owner_id"] for r in rooms])
    cutoff = now_ts() - STALE_SECONDS
    counts = {}
    async for p in db.room_presence.find({"last_seen": {"$gt": cutoff}}, {"_id": 0, "room_id": 1}):
        counts[p["room_id"]] = counts.get(p["room_id"], 0) + 1
    top = await top3_today()
    out = [room_card(r, owners, counts.get(r["room_id"], 0)) | {"day_rank": top.get(r["room_id"])} for r in rooms]
    out.sort(key=lambda x: (-(4 - (x["day_rank"] or 4)), -x["online"], -x["heat"]))
    pinned = sorted([r for r in out if r["display_id"] in pins], key=lambda r: pins.index(r["display_id"]))
    for r in pinned:
        r["pinned"] = True
    seen, unique = set(), pinned
    for r in out:
        if r.get("pinned"):
            continue
        oid = (r["owner"] or {}).get("user_id")
        if oid not in seen:
            seen.add(oid)
            unique.append(r)
    return unique


@api.get("/home/quick")
async def home_quick(user=Depends(current_user)):
    uid = user["user_id"]
    following = [f["following_id"] for f in await db.follows.find({"follower_id": uid}, {"_id": 0}).to_list(2000)]
    rooms = await db.rooms.find({"$or": [{"owner_id": uid}, {"owner_id": {"$in": following}}, {"admins": uid}]}, {"_id": 0}).to_list(300)
    cutoff = now_ts() - STALE_SECONDS
    counts = {}
    async for p in db.room_presence.find({"last_seen": {"$gt": cutoff}}, {"_id": 0, "room_id": 1, "user_id": 1}):
        counts[p["room_id"]] = counts.get(p["room_id"], 0) + 1
    owners = await users_by_ids([r["owner_id"] for r in rooms])

    def rel(r):
        return "mine" if r["owner_id"] == uid else "admin" if uid in r.get("admins", []) else "following"
    top = await top3_today()
    cards = [room_card(r, owners, counts.get(r["room_id"], 0)) | {"relation": rel(r), "day_rank": top.get(r["room_id"])} for r in rooms]
    order = {"mine": 0, "admin": 2, "following": 1}
    cards.sort(key=lambda c: (order[c["relation"]], -c["online"], -c["heat"]))
    pres = await db.room_presence.find({"user_id": {"$in": following}, "last_seen": {"$gt": cutoff}, "room_id": {"$not": {"$regex": "^sheep_"}}},
                                       {"_id": 0}).sort("last_seen", -1).to_list(300)
    room_ids = list({p["room_id"] for p in pres})
    live_rooms = {r["room_id"]: r for r in await db.rooms.find({"room_id": {"$in": room_ids}}, {"_id": 0, "room_id": 1, "name": 1}).to_list(300)}
    us = await users_by_ids([p["user_id"] for p in pres])
    friends, seen = [], set()
    for p in pres:
        if p["user_id"] in seen or p["room_id"] not in live_rooms or p["user_id"] not in us:
            continue
        if privacy_on(us[p["user_id"]], "stealth") or not privacy_of(us[p["user_id"]])["online_status"]:
            continue
        seen.add(p["user_id"])
        friends.append({"user": public_user(us[p["user_id"]]), "room_id": p["room_id"], "room_name": live_rooms[p["room_id"]]["name"]})
    return {"rooms": cards, "friends_online": friends}


@api.get("/rooms/mine")
async def my_room(user=Depends(current_user)):
    r = await db.rooms.find_one({"owner_id": user["user_id"]}, {"_id": 0, "room_id": 1, "name": 1, "mode": 1})
    return r or {}


@api.post("/rooms")
async def create_room(body: RoomIn, user=Depends(current_user)):
    if body.mode not in MODES:
        raise HTTPException(400, "Invalid mode")
    existing = await db.rooms.find_one({"owner_id": user["user_id"]}, {"_id": 0})
    if existing:
        if existing["mode"] != body.mode:
            await db.rooms.update_one({"room_id": existing["room_id"]}, {"$set": {"mode": body.mode, **({"queue": [], "current_song": None} if body.mode == "chat" else {})}})
        return {"room_id": existing["room_id"], "existing": True}
    covers = ["https://images.unsplash.com/photo-1507676184212-d03ab07a01bf?w=600&q=70",
              "https://images.unsplash.com/photo-1629327896333-7ecec1515ae5?w=600&q=70",
              "https://images.unsplash.com/photo-1526218626217-dc65a29bb444?w=600&q=70"]
    doc = {"room_id": uuid.uuid4().hex, "display_id": await unique_display_id("rooms"), "name": body.name.strip(), "mode": body.mode,
           "announcement": body.announcement[:200], "owner_id": user["user_id"], "locked": False, "pin_hash": None,
           "cover": random.choice(covers), "heat": 0, "seats": empty_seats(), "queue": [], "current_song": None, "created_at": now_iso()}
    await db.rooms.insert_one(doc)
    return {"room_id": doc["room_id"]}


@api.patch("/rooms/{room_id}")
async def update_room(room_id: str, body: RoomPatch, user=Depends(current_user)):
    room = await get_room(room_id)
    if not is_room_staff(room, user):
        raise HTTPException(403, "Only room owner/admin can change settings")
    upd = {}
    if body.name is not None and body.name.strip():
        upd["name"] = body.name.strip()[:40]
    if body.announcement is not None:
        upd["announcement"] = body.announcement[:200]
    if body.no_entry_fx is not None:
        upd["no_entry_fx"] = body.no_entry_fx
    if body.mode is not None:
        if body.mode not in MODES:
            raise HTTPException(400, "Invalid mode")
        upd["mode"] = body.mode
        if body.mode != room["mode"]:
            if body.mode in ("chat", "battle") or room["mode"] == "battle":
                upd["queue"], upd["current_song"] = [], None
            upd["battle"] = new_battle() if body.mode == "battle" else None
    if body.pin is not None:
        if not (len(body.pin) == 4 and body.pin.isdigit()):
            raise HTTPException(400, "PIN must be 4 digits")
        upd["pin_hash"] = hash_password(body.pin)
    if body.locked is not None:
        if body.locked and not (upd.get("pin_hash") or room.get("pin_hash")):
            raise HTTPException(400, "Set a 4-digit PIN to lock the room")
        upd["locked"] = body.locked
    if upd:
        await db.rooms.update_one({"room_id": room_id}, {"$set": upd})
        if "mode" in upd and upd["mode"] != room["mode"]:
            await post_msg(room_id, "system", f"Room switched to {upd['mode'].upper()} mode")
        if upd.get("locked") and (not room.get("locked") or "pin_hash" in upd):
            await db.room_presence.update_many({"room_id": room_id, "last_seen": {"$lt": now_ts() - STALE_SECONDS}}, {"$set": {"allowed": False}})
        if "locked" in upd and upd["locked"] != room.get("locked", False):
            await post_msg(room_id, "system", "Room locked" if upd["locked"] else "Room unlocked")
        await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/enter")
async def enter_room(room_id: str, body: EnterIn, user=Depends(current_user)):
    room = await get_room(room_id)
    if user["user_id"] in room.get("blocked", []) and not is_staff(user):
        raise HTTPException(403, "You are blocked from this room")
    p = await db.room_presence.find_one({"room_id": room_id, "user_id": user["user_id"]}, {"_id": 0})
    if room.get("locked") and not is_room_staff(room, user) and not (p and p.get("allowed")):
        if not body.pin or not verify_password(body.pin, room["pin_hash"]):
            raise HTTPException(423, "Room is locked. Enter correct 4-digit PIN")
    prev = await db.room_presence.find_one_and_update({"room_id": room_id, "user_id": user["user_id"]},
                                                      {"$set": {"allowed": True, "last_seen": now_ts()}}, upsert=True)
    await db.room_presence.update_one({"room_id": room_id, "user_id": user["user_id"]}, {"$set": {"entered_at": now_ts() - 1}})
    if not any(x["user_id"] == user["user_id"] for x in room["seats"]):
        await db.rooms.update_one({"room_id": room_id}, {"$unset": {f"points.{user['user_id']}": ""}})
    if not prev or prev.get("last_seen", 0) < now_ts() - STALE_SECONDS:
        welcomed = await db.rooms.find_one_and_update({"room_id": room_id, f"welcomed.{user['user_id']}": {"$not": {"$gt": now_ts() - 60}}},
                                                      {"$set": {f"welcomed.{user['user_id']}": now_ts()}})
        if welcomed:
            ve = active_video_entry(user)
            await post_msg(room_id, "enter", f"Welcome {user['name']}", user, {"entry": public_user(user).get("entry"), **({"video_entry": ve["video"], "video_entry_name": ve["name"]} if ve else {})})
    await notify(room_id)
    return {"ok": True}


async def require_member(room: dict, user: dict):
    if user["user_id"] in room.get("blocked", []) and not is_staff(user):
        raise HTTPException(403, "You are blocked from this room")
    p = await db.room_presence.find_one({"room_id": room["room_id"], "user_id": user["user_id"]}, {"_id": 0})
    if not p or not p.get("allowed"):
        raise HTTPException(423, "Enter the room first")


async def cleanup_stale(room: dict) -> dict:
    seated = [s["user_id"] for s in room["seats"] if s["user_id"]]
    if not seated:
        return room
    cutoff = now_ts() - STALE_SECONDS
    alive = {p["user_id"] async for p in db.room_presence.find({"room_id": room["room_id"], "user_id": {"$in": seated}, "last_seen": {"$gt": cutoff}}, {"_id": 0})}
    changed = False
    for s in room["seats"]:
        if s["user_id"] and s["user_id"] not in alive:
            await db.rooms.update_one({"room_id": room["room_id"]}, {"$unset": {f"points.{s['user_id']}": ""}})
            room.get("points", {}).pop(s["user_id"], None)
            s["user_id"], s["mic"] = None, False
            changed = True
    if changed:
        await set_seats(room["room_id"], room["seats"])
    return room


@api.get("/rooms/{room_id}/state")
async def room_state(room_id: str, since: float = 0, user=Depends(current_user)):
    room = await get_room(room_id)
    await require_member(room, user)
    t = now_ts()
    pres = await db.room_presence.find_one_and_update({"room_id": room_id, "user_id": user["user_id"]}, {"$set": {"last_seen": t}}, return_document=True)
    since = max(since, (pres or {}).get("entered_at", 0))
    if pres and pres.get("active_at", 0) < t - 60:
        await db.room_presence.update_one({"_id": pres["_id"]}, {"$set": {"active_at": t}})
        await add_active(user["user_id"], 1)
    room = await cleanup_stale(room)
    cur = room.get("current_song")
    if cur:
        ref = cur.get("started_at") or cur.get("created_at") or t
        singer_left = room["mode"] not in STAGE_MODES and not any(s["user_id"] == cur["singer_id"] for s in room["seats"])
        if not singer_left and ref < t - 10:
            sp = await db.room_presence.find_one({"room_id": room_id, "user_id": cur["singer_id"]}, {"_id": 0, "last_seen": 1})
            singer_left = not sp or sp.get("last_seen", 0) < t - STALE_SECONDS  # singer closed the app / left the room
        waited_too_long = not cur.get("started_at") and cur.get("created_at", t) < t - 90  # singer never pressed Start
        if (singer_left and ref < t - 10) or waited_too_long:
            await advance_song(room_id)
            await notify(room_id)
            room = await get_room(room_id)
    staff = is_room_staff(room, user)
    online_q = {"room_id": room_id, "last_seen": {"$gt": t - STALE_SECONDS}}
    online_total = await db.room_presence.count_documents(online_q)
    online_docs = await db.room_presence.find(online_q, {"_id": 0, "user_id": 1}).sort("last_seen", -1).to_list(60)
    cur = room.get("current_song")
    ids = [s["user_id"] for s in room["seats"]] + [p["user_id"] for p in online_docs[:30]] + [room["owner_id"]]
    ids += [q["user_id"] for q in room.get("queue", [])] + ([cur["singer_id"]] if cur else [])
    reqs = []
    ids += room.get("admins", [])
    if staff:
        reqs = await db.seat_requests.find({"room_id": room_id, "status": "pending"}, {"_id": 0}).sort("created_at", 1).to_list(50)
        ids += [r["user_id"] for r in reqs] + room.get("blocked", []) + room.get("muted", [])
    us = await users_by_ids(ids)
    song_ids = [q["song_id"] for q in room.get("queue", [])] + ([cur["song_id"]] if cur else [])
    songs = {s["song_id"]: s async for s in db.songs.find({"song_id": {"$in": song_ids}}, {"_id": 0})}
    battle = await battle_view(room)
    mq = {"room_id": room_id, "ts": {"$gt": since}}
    msgs = await db.room_messages.find(mq, {"_id": 0}).sort("ts", -1).limit(40).to_list(40)
    my_req = await db.seat_requests.find_one({"room_id": room_id, "user_id": user["user_id"], "status": "pending"}, {"_id": 0})
    vis_docs = [p for p in online_docs if p["user_id"] == user["user_id"] or not privacy_on(us.get(p["user_id"]), "stealth")]
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    return {
        "server_time": t,
        "room": {**room_card(room, us, max(len(vis_docs), online_total - (len(online_docs) - len(vis_docs)))), "owner_id": room["owner_id"], "has_pin": bool(room.get("pin_hash")), "no_entry_fx": bool(room.get("no_entry_fx"))},
        "seats": [{**s, "user": public_user(us.get(s["user_id"])), "points": room.get("points", {}).get(s["user_id"] or "", 0)} for s in room["seats"]],
        "online_users": [public_user(us[p["user_id"]]) for p in vis_docs[:30] if p["user_id"] in us],
        "is_staff": staff,
        "room_role": room_role(room, user),
        "admins": [public_user(us[i]) for i in room.get("admins", []) if i in us],
        "muted_ids": room.get("muted", []),
        "blocked_users": [public_user(us[i]) for i in room.get("blocked", []) if i in us] if staff else [],
        "muted_users": [public_user(us[i]) for i in room.get("muted", []) if i in us] if staff else [],
        "requests": [{**r, "user": public_user(us.get(r["user_id"]))} for r in reqs],
        "my_request": my_req,
        "my_invite": await db.seat_invites.find_one({"room_id": room_id, "user_id": user["user_id"], "status": "pending"}, {"_id": 0}),
        "ludo": room.get("ludo"),
        "battle": battle,
        "reaction_price": SETTINGS.get("reaction_price", 10),
        "queue": [{**q, "song": song_view(songs[q["song_id"]]) if q["song_id"] in songs else None, "user": public_user(us.get(q["user_id"]))} for q in room.get("queue", [])],
        "current_song": {**cur, "song": song_view(songs.get(cur["song_id"], {})), "singer": public_user(us.get(cur["singer_id"]))} if cur else None,
        "messages": list(reversed(msgs)),
        "me": me_view(me),
        "gift_banner": await latest_gift_banner(),
        "big_win": GAME_BIG_WIN if GAME_BIG_WIN and now_ts() - GAME_BIG_WIN["ts"] < 25 else None,
    }


@api.post("/rooms/{room_id}/leave")
async def leave_room(room_id: str, user=Depends(current_user)):
    room = await get_room(room_id)
    seats = room["seats"]
    for s in seats:
        if s["user_id"] == user["user_id"]:
            s["user_id"], s["mic"] = None, False
    await set_seats(room_id, seats)
    if (room.get("current_song") or {}).get("singer_id") == user["user_id"]:
        await advance_song(room_id)  # singer left without ending: cut the song for everyone
    await db.rooms.update_one({"room_id": room_id}, {"$unset": {f"points.{user['user_id']}": ""}})
    await db.room_presence.update_one({"room_id": room_id, "user_id": user["user_id"]}, {"$set": {"last_seen": 0}})
    await db.seat_requests.update_many({"room_id": room_id, "user_id": user["user_id"], "status": "pending"}, {"$set": {"status": "cancelled"}})
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/seat/take")
async def take_seat(room_id: str, body: SeatIn, user=Depends(current_user)):
    room = await get_room(room_id)
    await require_member(room, user)
    staff = is_room_staff(room, user)
    if body.index >= len(room["seats"]):
        raise HTTPException(400, "Seat not found")
    seat = room["seats"][body.index]
    if body.index == 0 and not staff:
        raise HTTPException(403, "Host seat is only for room owner/admin")
    if seat["user_id"]:
        raise HTTPException(400, "Seat is already taken")
    if seat["locked"] and not staff:
        raise HTTPException(400, "This seat is locked")
    if staff:
        place_user(room["seats"], body.index, user["user_id"])
        await set_seats(room_id, room["seats"])
        await notify(room_id)
        return {"status": "seated"}
    existing = await db.seat_requests.find_one({"room_id": room_id, "user_id": user["user_id"], "status": "pending"})
    if existing:
        await db.seat_requests.update_one({"id": existing["id"]}, {"$set": {"seat_index": body.index}})
    else:
        await db.seat_requests.insert_one({"id": uuid.uuid4().hex, "room_id": room_id, "user_id": user["user_id"],
                                           "seat_index": body.index, "status": "pending", "created_at": now_ts()})
    await notify(room_id)
    return {"status": "requested"}


@api.post("/rooms/{room_id}/seat/leave")
async def leave_seat(room_id: str, user=Depends(current_user)):
    room = await get_room(room_id)
    for s in room["seats"]:
        if s["user_id"] == user["user_id"]:
            s["user_id"], s["mic"] = None, False
    await set_seats(room_id, room["seats"])
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/request/cancel")
async def cancel_request(room_id: str, user=Depends(current_user)):
    await db.seat_requests.update_many({"room_id": room_id, "user_id": user["user_id"], "status": "pending"}, {"$set": {"status": "cancelled"}})
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/requests/{req_id}/{action}")
async def handle_request(room_id: str, req_id: str, action: str, user=Depends(current_user)):
    room = await get_room(room_id)
    if not is_room_staff(room, user):
        raise HTTPException(403, "Only host can approve")
    req = await db.seat_requests.find_one({"id": req_id, "room_id": room_id, "status": "pending"}, {"_id": 0})
    if not req:
        raise HTTPException(404, "Request not found")
    if action == "reject":
        await db.seat_requests.update_one({"id": req_id}, {"$set": {"status": "rejected"}})
        await notify(room_id)
        return {"ok": True}
    if action != "approve":
        raise HTTPException(400, "Invalid action")
    seats = room["seats"]
    idx = req["seat_index"]
    if idx == 0 or seats[idx]["user_id"] or seats[idx]["locked"]:
        free = [s["index"] for s in seats[1:] if not s["user_id"] and not s["locked"]]
        if not free:
            raise HTTPException(400, "No free seat available")
        idx = free[0]
    place_user(seats, idx, req["user_id"])
    await set_seats(room_id, seats)
    await db.seat_requests.update_one({"id": req_id}, {"$set": {"status": "approved"}})
    u = await db.users.find_one({"user_id": req["user_id"]}, {"_id": 0})
    await post_msg(room_id, "system", f"{u['name'] if u else 'User'} joined seat {idx}")
    await notify(room_id)
    return {"ok": True, "seat_index": idx}


@api.post("/rooms/{room_id}/seat/{index}/kick")
async def kick_seat(room_id: str, index: int, user=Depends(current_user)):
    room = await get_room(room_id)
    if not is_room_staff(room, user) or not 0 <= index < len(room["seats"]):
        raise HTTPException(403, "Not allowed")
    room["seats"][index]["user_id"], room["seats"][index]["mic"] = None, False
    await set_seats(room_id, room["seats"])
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/seat/{index}/lock")
async def lock_seat(room_id: str, index: int, user=Depends(current_user)):
    room = await get_room(room_id)
    if not is_room_staff(room, user) or not 1 <= index < len(room["seats"]):
        raise HTTPException(403, "Not allowed")
    s = room["seats"][index]
    s["locked"] = not s["locked"]
    if s["locked"]:
        s["user_id"], s["mic"] = None, False
    await set_seats(room_id, room["seats"])
    await notify(room_id)
    return {"locked": s["locked"]}


@api.post("/rooms/{room_id}/mic")
async def set_mic(room_id: str, body: MicIn, user=Depends(current_user)):
    room = await get_room(room_id)
    seat = next((s for s in room["seats"] if s["user_id"] == user["user_id"]), None)
    is_singer = room["mode"] in STAGE_MODES and (room.get("current_song") or {}).get("singer_id") == user["user_id"]
    if not seat and not is_singer:
        raise HTTPException(400, "Take a seat first to use the mic")
    if body.on and (user.get("muted") or user["user_id"] in room.get("muted", [])):
        raise HTTPException(403, "You are muted in this room")
    if not seat:
        return {"ok": True}
    seat["mic"] = body.on
    await set_seats(room_id, room["seats"])
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/chat")
async def room_chat(room_id: str, body: ChatIn, user=Depends(current_user)):
    await abuse_guard(user, body.text)
    room = await get_room(room_id)
    await require_member(room, user)
    if user.get("muted") or user["user_id"] in room.get("muted", []):
        raise HTTPException(403, "You are muted in this room")
    mid = await post_msg(room_id, "chat", body.text.strip(), user)
    ai_recheck(body.text, "room_messages", {"id": mid}, room_id, user["user_id"])
    await add_active(user["user_id"], 1)
    await notify(room_id)
    return {"ok": True}


BATTLE_SHOW_AFTER = 20


def new_battle() -> dict:
    return {"id": uuid.uuid4().hex, "status": "lobby", "a": None, "b": None, "turn": None, "score": {"a": 0, "b": 0}, "winner": None, "ended_at": None}


class BattlePickIn(BaseModel):
    song_id: str


async def battle_pick(room: dict, user: dict, song_id: str):
    if not await db.songs.find_one({"song_id": song_id}):
        raise HTTPException(404, "Song not found")
    b = room.get("battle") or new_battle()
    if b["status"] == "ended":
        b = new_battle()
    if b["status"] != "lobby":
        raise HTTPException(400, "Battle is live - wait for the next battle")
    slot = next((k for k in ("a", "b") if b[k] and b[k]["user_id"] == user["user_id"]), None)
    slot = slot or next((k for k in ("a", "b") if not b[k]), None)
    if not slot:
        raise HTTPException(400, "Both battle singers are already set")
    prev = b[slot]
    b[slot] = {"user_id": user["user_id"], "song_id": song_id}
    res = await db.rooms.update_one({"room_id": room["room_id"], "battle.id": b["id"], f"battle.{slot}": prev} if room.get("battle") and room["battle"]["id"] == b["id"]
                                    else {"room_id": room["room_id"]}, {"$set": {"battle": b} if not room.get("battle") or room["battle"]["id"] != b["id"] else {f"battle.{slot}": b[slot]}})
    if not res.modified_count:
        raise HTTPException(409, "Someone just took that slot - try again")
    await post_msg(room["room_id"], "system", f"{user['name']} joined the battle as Singer {slot.upper()}")
    await notify(room["room_id"])
    return {"ok": True, "slot": slot}


@api.post("/rooms/{room_id}/battle/pick")
async def battle_pick_ep(room_id: str, body: BattlePickIn, user=Depends(current_user)):
    room = await get_room(room_id)
    await require_member(room, user)
    if room["mode"] != "battle":
        raise HTTPException(400, "Room is not in battle mode")
    return await battle_pick(room, user, body.song_id)


@api.post("/rooms/{room_id}/battle/leave")
async def battle_leave(room_id: str, user=Depends(current_user)):
    room = await get_room(room_id)
    await require_member(room, user)
    b = room.get("battle")
    if not b or b["status"] != "lobby":
        raise HTTPException(400, "You can leave only before the battle starts")
    for k in ("a", "b"):
        if b[k] and b[k]["user_id"] == user["user_id"]:
            b[k] = None
    if not b["a"] and b["b"]:
        b["a"], b["b"] = b["b"], None
    await db.rooms.update_one({"room_id": room_id}, {"$set": {"battle": b}})
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/battle/start")
async def battle_start(room_id: str, user=Depends(current_user)):
    room = await get_room(room_id)
    if not is_room_staff(room, user):
        raise HTTPException(403, "Only room owner or admin can start a battle")
    b = room.get("battle")
    if room["mode"] != "battle" or not b or b["status"] != "lobby":
        raise HTTPException(400, "No battle waiting to start")
    if not (b["a"] and b["b"]):
        raise HTTPException(400, "Both singers must pick a track first")
    b.update({"status": "live", "turn": "a", "score": {"a": 0, "b": 0}, "winner": None})
    cur = {"song_id": b["a"]["song_id"], "singer_id": b["a"]["user_id"], "started_at": now_ts() + 2, "created_at": now_ts(), "score": 0}
    await db.rooms.update_one({"room_id": room_id}, {"$set": {"battle": b, "current_song": cur, "queue": []}})
    us = await users_by_ids([b["a"]["user_id"], b["b"]["user_id"]])
    await post_msg(room_id, "system", f"Battle started: {us[b['a']['user_id']]['name']} vs {us[b['b']['user_id']]['name']}! Most gifts wins")
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/battle/reset")
async def battle_reset(room_id: str, user=Depends(current_user)):
    room = await get_room(room_id)
    if not is_room_staff(room, user):
        raise HTTPException(403, "Only room owner or admin can reset the battle")
    await db.rooms.update_one({"room_id": room_id}, {"$set": {"battle": new_battle(), "current_song": None}})
    await notify(room_id)
    return {"ok": True}


async def battle_advance(room: dict):
    b = room.get("battle")
    rid = room["room_id"]
    if not b or b["status"] != "live":
        await db.rooms.update_one({"room_id": rid}, {"$set": {"current_song": None}})
        return
    if b["turn"] == "a":
        cur = {"song_id": b["b"]["song_id"], "singer_id": b["b"]["user_id"], "started_at": now_ts() + 2, "created_at": now_ts(), "score": 0}
        res = await db.rooms.update_one({"room_id": rid, "battle.id": b["id"], "battle.turn": "a", "battle.status": "live"},
                                        {"$set": {"battle.turn": "b", "current_song": cur}})
        if not res.modified_count:
            return
        u = await db.users.find_one({"user_id": b["b"]["user_id"]}, {"_id": 0, "name": 1})
        await post_msg(rid, "system", f"Round 2: {u['name'] if u else 'Singer B'} is singing now!")
        return
    sa, sb = b["score"]["a"], b["score"]["b"]
    winner = "a" if sa > sb else "b" if sb > sa else "draw"
    res = await db.rooms.update_one({"room_id": rid, "battle.id": b["id"], "battle.turn": "b", "battle.status": "live"},
                                    {"$set": {"battle.status": "ended", "battle.winner": winner, "battle.turn": None,
                                              "battle.ended_at": now_ts(), "current_song": None}})
    if not res.modified_count:
        return
    if winner == "draw":
        await post_msg(rid, "system", "Battle ended in a draw!")
    else:
        u = await db.users.find_one({"user_id": b[winner]["user_id"]}, {"_id": 0, "name": 1})
        await post_msg(rid, "system", f"{u['name'] if u else 'Singer'} WON the battle!")


async def battle_view(room: dict) -> Optional[dict]:
    if room["mode"] != "battle":
        return None
    b = room.get("battle") or new_battle()
    if b["status"] == "ended" and now_ts() > (b.get("ended_at") or 0) + BATTLE_SHOW_AFTER:
        b = new_battle()
        await db.rooms.update_one({"room_id": room["room_id"]}, {"$set": {"battle": b}})
    ids = [b[k]["user_id"] for k in ("a", "b") if b[k]]
    us = await users_by_ids(ids)
    songs = {x["song_id"]: x async for x in db.songs.find({"song_id": {"$in": [b[k]["song_id"] for k in ("a", "b") if b[k]]}}, {"_id": 0})}

    def side(k):
        if not b[k]:
            return None
        sg = songs.get(b[k]["song_id"])
        return {"user": public_user(us.get(b[k]["user_id"])), "song": {"song_id": sg["song_id"], "title": sg.get("title"), "artist": sg.get("artist")} if sg else None}
    return {"id": b["id"], "status": b["status"], "a": side("a"), "b": side("b"), "turn": b["turn"], "score": b["score"], "winner": b["winner"]}


_GIFT_BANNER = {"ts": 0, "doc": None}


async def latest_gift_banner():
    if now_ts() - _GIFT_BANNER["ts"] > 2:
        d = await db.gift_banners.find_one({"ts": {"$gt": now_ts() - 12}}, {"_id": 0}, sort=[("ts", -1)])
        _GIFT_BANNER.update(ts=now_ts(), doc=d)
    return _GIFT_BANNER["doc"]


@api.post("/rooms/{room_id}/gift")
async def send_gift(room_id: str, body: GiftIn, user=Depends(current_user)):
    room = await get_room(room_id)
    await require_member(room, user)
    gift = await find_gift(body.gift_id)
    if not gift:
        raise HTTPException(400, "Invalid gift")
    target = await db.users.find_one({"user_id": body.to_user_id}, {"_id": 0, "password_hash": 0})
    if not target:
        raise HTTPException(404, "Receiver not found")
    if gift.get("cp") and not user.get("cp_partner_id"):
        raise HTTPException(400, "Only users with a CP tag can send CP gifts")
    total = gift["price"] * body.count
    q = {"user_id": user["user_id"]} if user["role"] == "owner" else {"user_id": user["user_id"], "coins": {"$gte": total}}
    inc = {"exp": total} if user["role"] == "owner" else {"coins": -total, "exp": total}
    before = await db.users.find_one_and_update(q, {"$inc": inc}, projection={"exp": 1})
    if not before:
        raise HTTPException(400, "Not enough coins")
    old_exp = before.get("exp", 0)
    reward = sum(int(lv.get("reward", 0)) for lv in SETTINGS.get("wealth_levels", []) if old_exp < lv.get("required", 0) <= old_exp + total)
    if reward:
        await db.users.update_one({"user_id": user["user_id"]}, {"$inc": {"coins": reward}})
        await notify_user(user["user_id"], "wallet", f"Wealth level up! {reward:,} upgrade coins have been credited to your account")
    recv = gift_diamonds(int(total * (1 - POOL_PCT)) if gift.get("pool") else total)
    await db.users.update_one({"user_id": body.to_user_id}, {"$inc": {"charm": total, "diamonds": recv}})
    if target.get("cp_partner_id") == user["user_id"]:
        await cp_add(user["user_id"], body.to_user_id, "gift", total)
    await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": body.to_user_id, "kind": "gift_in", "diamonds": recv, "coins": 0,
                                     "note": f"{gift['name']} x{body.count} from {user['name']}", "ts": now_ts()})
    await db.gift_logs.insert_one({"from_id": user["user_id"], "to_id": body.to_user_id, "total": total, "room_id": room_id, "ts": now_ts(),
                                   "gift_id": gift["id"], "count": body.count, "gift": {k: gift.get(k) for k in ("id", "name", "price", "icon", "image", "color", "anim", "fx")}})
    await db.rooms.update_one({"room_id": room_id}, {"$inc": {"heat": total, f"points.{body.to_user_id}": total}})
    await treasure_add(room_id, total)
    bt = room.get("battle")
    bt_ids = {k: bt[k]["user_id"] for k in ("a", "b") if bt and bt.get(k)} if bt else {}
    if bt and bt.get("status") == "live" and body.to_user_id in bt_ids.values():
        side = "a" if bt_ids.get("a") == body.to_user_id else "b"
        await db.rooms.update_one({"room_id": room_id, "battle.id": bt["id"]}, {"$inc": {f"battle.score.{side}": total}})
    lucky = None
    if gift.get("lucky"):
        times, best = lucky_roll(body.count, gift.get("return_pct", 0))
        if times:
            won = times * gift["price"]
            await db.users.update_one({"user_id": user["user_id"]}, {"$inc": {"coins": won}})
            lucky = {"times": times, "coins": won, "best": best}
    pool = await pool_gift_sent(room_id, user, total, body.count) if gift.get("pool") else None
    pub_gift = {k: v for k, v in gift.items() if k != "return_pct"}
    await post_msg(room_id, "gift", f"sent {gift['name']} x{body.count} to {target['name']}", user,
                   {"gift": pub_gift, "count": body.count, "to": public_user(target), "lucky": lucky})
    if gift.get("fx"):
        await db.gift_banners.insert_one({"id": uuid.uuid4().hex, "from": public_user(user), "to": public_user(target), "count": body.count, "ts": now_ts(),
                                          "gift": {"name": gift["name"], "image": gift.get("image"), "cp": bool(gift.get("cp"))},
                                          "room_id": room_id, "room_name": room.get("name"), "display_id": room.get("display_id")})
        _GIFT_BANNER["ts"] = 0
    if lucky:
        await post_msg(room_id, "lucky", f"sent lucky gifts, got {lucky['times']} times rewards and worth {lucky['coins']} coins", user, {"lucky": lucky})
    await add_active(user["user_id"], 2)
    await notify_user(body.to_user_id, "room_gift", f"sent you {gift['name']} x{body.count} in a room", user, room_id)
    await notify(room_id)
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0})
    return {"ok": True, "coins": me.get("coins", 0), "lucky": lucky, "pool": pool}


async def advance_song(room_id: str):
    room = await get_room(room_id)
    if room["mode"] == "battle":
        await battle_advance(room)
        return
    queue = room.get("queue", [])
    seated = {s["user_id"] for s in room["seats"] if s["user_id"]}
    while queue and room["mode"] != "singing" and queue[0]["user_id"] not in seated:
        queue.pop(0)
    cur = None
    if queue:
        nxt = queue.pop(0)
        # the track waits until the singer presses Start (POST /song/start)
        cur = {"song_id": nxt["song_id"], "singer_id": nxt["user_id"], "started_at": None, "created_at": now_ts(), "score": 0}
    await db.rooms.update_one({"room_id": room_id}, {"$set": {"queue": queue, "current_song": cur}})
    if cur:
        s = await db.songs.find_one({"song_id": cur["song_id"]}, {"_id": 0})
        u = await db.users.find_one({"user_id": cur["singer_id"]}, {"_id": 0})
        await post_msg(room_id, "system", f"{u['name'] if u else 'Someone'} is getting ready to sing {s['title'] if s else ''}")


class QueueOrderIn(BaseModel):
    ids: list[str]


def can_manage_queue(room: dict, user: dict) -> bool:
    host = room["seats"][0].get("user_id") if room.get("seats") else None
    return bool(room_role(room, user)) or host == user["user_id"]


SEAT_EMOJIS = {"cat-with-tears-of-joy", "grinning-cat-with-smiling-eyes", "smiling-cat-with-heart-eyes", "kissing-cat", "crying-cat", "weary-cat", "cat-with-wry-smile", "face-with-tears-of-joy", "rolling-on-the-floor-laughing", "grinning-face-with-smiling-eyes", "smiling-face-with-heart-eyes", "smiling-face-with-hearts", "face-blowing-a-kiss", "star-struck", "partying-face", "smiling-face-with-sunglasses", "hugging-face", "pleading-face", "loudly-crying-face", "angry-face", "face-screaming-in-fear", "thinking-face", "face-with-rolling-eyes", "exploding-head", "drooling-face", "sleeping-face", "money-mouth-face", "smiling-face-with-horns", "ghost", "clown-face", "see-no-evil-monkey", "shushing-face", "heart-on-fire", "sparkling-heart", "revolving-hearts", "broken-heart"}
REACTIONS = {"2615": "Coffee", "1f339": "Rose", "1f48b": "Kiss", "1fa74": "Slipper", "1f345": "Tomato", "1f4a3": "Bomb", "1f37a": "Beer", "1f382": "Cake"}


class EmojiIn(BaseModel):
    code: str


class ReactIn(BaseModel):
    to_user_id: str
    code: str


@api.post("/rooms/{room_id}/emoji")
async def seat_emoji(room_id: str, body: EmojiIn, user=Depends(current_user)):
    room = await get_room(room_id)
    if body.code not in SEAT_EMOJIS:
        raise HTTPException(400, "Invalid emoji")
    if not any(s.get("user_id") == user["user_id"] for s in room["seats"]):
        raise HTTPException(400, "Take a seat to send emoji")
    await post_msg(room_id, "emoji", "", user, {"code": body.code})
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/react")
async def send_reaction(room_id: str, body: ReactIn, user=Depends(current_user)):
    await get_room(room_id)
    if body.code not in REACTIONS:
        raise HTTPException(400, "Invalid reaction")
    target = await db.users.find_one({"user_id": body.to_user_id}, {"_id": 0})
    if not target or target["user_id"] == user["user_id"]:
        raise HTTPException(400, "Invalid user")
    price = int(SETTINGS.get("reaction_price", 10))
    if price and user.get("role") != "owner":
        res = await db.users.update_one({"user_id": user["user_id"], "coins": {"$gte": price}}, {"$inc": {"coins": -price}})
        if not res.modified_count:
            raise HTTPException(400, "Not enough coins, please recharge")
    await post_msg(room_id, "react", f"sent {REACTIONS[body.code]} to {target['name']}", user, {"code": body.code, "to": public_user(target)})
    await notify(room_id)
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0})
    return {"ok": True, "coins": me.get("coins", 0), "price": price}


@api.post("/rooms/{room_id}/queue/reorder")
async def reorder_queue(room_id: str, body: QueueOrderIn, user=Depends(current_user)):
    room = await get_room(room_id)
    if not can_manage_queue(room, user):
        raise HTTPException(403, "Only the host, room owner or admin can change the queue")
    q = {x["id"]: x for x in room.get("queue", [])}
    if set(body.ids) != set(q):
        raise HTTPException(400, "The queue has changed, refresh and try again")
    await db.rooms.update_one({"room_id": room_id}, {"$set": {"queue": [q[i] for i in body.ids]}})
    await notify(room_id)
    return {"ok": True}


@api.delete("/rooms/{room_id}/queue/{qid}")
async def remove_queue_item(room_id: str, qid: str, user=Depends(current_user)):
    room = await get_room(room_id)
    item = next((x for x in room.get("queue", []) if x["id"] == qid), None)
    if not item:
        raise HTTPException(404, "Queue item not found")
    if item["user_id"] != user["user_id"] and not can_manage_queue(room, user):
        raise HTTPException(403, "Not allowed")
    await db.rooms.update_one({"room_id": room_id}, {"$pull": {"queue": {"id": qid}}})
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/queue")
async def queue_song(room_id: str, body: QueueIn, user=Depends(current_user)):
    room = await get_room(room_id)
    if room["mode"] == "battle":
        await require_member(room, user)
        return await battle_pick(room, user, body.song_id)
    if room["mode"] == "chat":
        raise HTTPException(400, "Songs are not available in chat mode")
    if room["mode"] != "singing" and not any(s["user_id"] == user["user_id"] for s in room["seats"]):
        raise HTTPException(400, "Users off the seats should apply for seat first")
    if not await db.songs.find_one({"song_id": body.song_id}):
        raise HTTPException(404, "Song not found")
    mine = [q for q in room.get("queue", []) if q["user_id"] == user["user_id"]]
    if len(mine) >= 2:
        raise HTTPException(400, "You can pick max 2 songs at a time")
    await db.rooms.update_one({"room_id": room_id}, {"$push": {"queue": {"id": uuid.uuid4().hex, "song_id": body.song_id, "user_id": user["user_id"]}}})
    if not room.get("current_song"):
        await advance_song(room_id)
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/song/start")
async def start_song(room_id: str, user=Depends(current_user)):
    room = await get_room(room_id)
    cur = room.get("current_song")
    if not cur or cur["singer_id"] != user["user_id"]:
        raise HTTPException(403, "Only the singer can start this song")
    if cur.get("started_at"):
        return {"ok": True, "started_at": cur["started_at"]}
    at = now_ts() + 1.5
    await db.rooms.update_one({"room_id": room_id, "current_song.singer_id": user["user_id"]}, {"$set": {"current_song.started_at": at}})
    await notify(room_id)
    return {"ok": True, "started_at": at}


@api.post("/rooms/{room_id}/song/end")
async def end_song(room_id: str, user=Depends(current_user)):
    room = await get_room(room_id)
    cur = room.get("current_song")
    if not cur:
        return {"ok": True}
    if cur["singer_id"] != user["user_id"] and not is_room_staff(room, user):
        raise HTTPException(403, "Only the singer or host can skip")
    if cur.get("score"):
        u = await db.users.find_one({"user_id": cur["singer_id"]}, {"_id": 0})
        await post_msg(room_id, "system", f"{u['name'] if u else 'Singer'} finished with {cur['score']} score")
    await advance_song(room_id)
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/song/score")
async def song_score(room_id: str, body: ScoreIn, user=Depends(current_user)):
    await db.rooms.update_one({"room_id": room_id, "current_song.singer_id": user["user_id"]}, {"$set": {"current_song.score": body.score}})
    return {"ok": True}


# ---------------- room moderation / customisation ----------------
@api.post("/rooms/{room_id}/users/{uid}/{action}")
async def room_user_action(room_id: str, uid: str, action: str, user=Depends(current_user)):
    room = await get_room(room_id)
    role = room_role(room, user)
    if not role:
        raise HTTPException(403, "Only room owner/admin can do this")
    if uid == room["owner_id"] or uid == user["user_id"]:
        raise HTTPException(400, "Not allowed on this user")
    target = await db.users.find_one({"user_id": uid}, {"_id": 0, "password_hash": 0})
    if not target:
        raise HTTPException(404, "User not found")
    if is_staff(target) and role != "official":
        raise HTTPException(403, "Cannot act on official staff")
    if action in ("admin", "unadmin"):
        if role == "admin":
            raise HTTPException(403, "Only room owner can manage room admins")
        op = "$addToSet" if action == "admin" else "$pull"
        await db.rooms.update_one({"room_id": room_id}, {op: {"admins": uid}})
        msg = f"{target['name']} is now room admin" if action == "admin" else f"{target['name']} removed from room admin"
    elif action in ("mute", "unmute"):
        if role == "admin" and uid in room.get("admins", []):
            raise HTTPException(403, "Room admin cannot mute another admin")
        op = "$addToSet" if action == "mute" else "$pull"
        await db.rooms.update_one({"room_id": room_id}, {op: {"muted": uid}})
        if action == "mute":
            for s in room["seats"]:
                if s["user_id"] == uid:
                    s["mic"] = False
            await set_seats(room_id, room["seats"])
        msg = f"{target['name']} was {'muted' if action == 'mute' else 'unmuted'}"
    elif action in ("block", "unblock"):
        if role == "admin" and uid in room.get("admins", []):
            raise HTTPException(403, "Room admin cannot block another admin")
        if action == "block":
            for s in room["seats"]:
                if s["user_id"] == uid:
                    s["user_id"], s["mic"] = None, False
            await db.rooms.update_one({"room_id": room_id}, {"$addToSet": {"blocked": uid}, "$pull": {"admins": uid}, "$set": {"seats": room["seats"]}})
            await db.room_presence.update_one({"room_id": room_id, "user_id": uid}, {"$set": {"allowed": False, "last_seen": 0}})
            ws = ROOM_SOCKETS.get(room_id, {}).get(uid)
            if ws:
                await ws_send(ws, {"type": "blocked"})
        else:
            await db.rooms.update_one({"room_id": room_id}, {"$pull": {"blocked": uid}})
        msg = f"{target['name']} was {'blocked' if action == 'block' else 'unblocked'}"
    else:
        raise HTTPException(400, "Invalid action")
    await post_msg(room_id, "system", msg)
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/cover")
async def room_cover(room_id: str, image: UploadFile = File(...), user=Depends(current_user)):
    room = await get_room(room_id)
    if not is_room_staff(room, user):
        raise HTTPException(403, "Only room owner/admin can change room DP")
    url = await save_upload(image, "rooms", user["user_id"], "image/")
    await db.rooms.update_one({"room_id": room_id}, {"$set": {"cover": url}})
    await notify(room_id)
    return {"cover": url}


class ThemeIn(BaseModel):
    item_id: Optional[str] = None


@api.post("/rooms/{room_id}/theme")
async def room_theme(room_id: str, body: ThemeIn, user=Depends(current_user)):
    room = await get_room(room_id)
    if not is_room_staff(room, user):
        raise HTTPException(403, "Only room owner/admin can change theme")
    url = None
    if body.item_id:
        item = await db.store_items.find_one({"item_id": body.item_id, "type": "theme"}, {"_id": 0})
        if not item:
            raise HTTPException(404, "Theme not found")
        if not is_staff(user) and body.item_id not in user.get("owned", []):
            raise HTTPException(403, "Buy this theme in the Store first")
        url = item["image"]
    await db.rooms.update_one({"room_id": room_id}, {"$set": {"theme_url": url}})
    await notify(room_id)
    return {"theme_url": url}


# ---------------- notifications ----------------
@api.get("/notifications")
async def list_notifications(types: str = "", user=Depends(current_user)):
    q = {"user_id": user["user_id"]}
    if types:
        q["type"] = {"$in": types.split(",")}
    docs = await db.notifications.find(q, {"_id": 0}).sort("ts", -1).limit(100).to_list(100)
    if "event" in types.split(","):
        have = {d.get("ref") for d in docs if d["type"] == "event"}
        for b in await db.store_items.find({"type": "banner", "deleted": {"$ne": True}, "item_id": {"$nin": list(have)}}, {"_id": 0}).to_list(50):
            ts = datetime.fromisoformat(b["created_at"]).timestamp() if b.get("created_at") else 0
            docs.append({"id": f"ev_{b['item_id']}", "user_id": user["user_id"], "type": "event", "title": b["name"], "image": b["image"],
                         "text": (b.get("content") or "").strip()[:300] or "Tap to see full details and rewards.", "ref": b["item_id"], "from": None, "read": True, "ts": ts})
        if "referral" not in have:
            _, start, end = ref_event_period()
            docs.append({"id": "ev_referral", "user_id": user["user_id"], "type": "event", "title": "Invite & Earn 3M Coins", "image": "/game/referral_banner.webp",
                         "text": f"Invite new friends: you and your friend both get {REF_EVENT_COINS:,} coins. Top 3 inviters win 20M / 15M / 10M coins!",
                         "ref": "referral", "from": None, "read": True, "ts": start})
        docs.sort(key=lambda d: -d["ts"])
    return docs


@api.get("/notifications/unread")
async def unread_counts(user=Depends(current_user)):
    n = await db.notifications.count_documents({"user_id": user["user_id"], "read": False})
    m = await db.dms.count_documents({"to_id": user["user_id"], "read": False})
    rows = await db.notifications.aggregate([{"$match": {"user_id": user["user_id"], "read": False}}, {"$group": {"_id": "$type", "n": {"$sum": 1}}}]).to_list(50)
    return {"notifications": n, "messages": m, "by_type": {r["_id"]: r["n"] for r in rows}}


@api.post("/notifications/read")
async def read_notifications(types: str = "", user=Depends(current_user)):
    q = {"user_id": user["user_id"], "read": False}
    if types:
        q["type"] = {"$in": types.split(",")}
    await db.notifications.update_many(q, {"$set": {"read": True}})
    return {"ok": True}


# ---------------- cover comments / drafts ----------------
class CommentIn(BaseModel):
    text: str = Field(min_length=1, max_length=300)


@api.get("/covers/{cover_id}/comments")
async def cover_comments(cover_id: str, user=Depends(current_user)):
    return await db.cover_comments.find({"cover_id": cover_id}, {"_id": 0}).sort("ts", 1).limit(200).to_list(200)


@api.post("/covers/{cover_id}/comments")
async def add_comment(cover_id: str, body: CommentIn, user=Depends(current_user)):
    c = await db.covers.find_one({"cover_id": cover_id}, {"_id": 0})
    if not c:
        raise HTTPException(404, "Cover not found")
    if user.get("muted"):
        raise HTTPException(403, "Your ID is muted")
    doc = {"id": uuid.uuid4().hex, "cover_id": cover_id, "text": body.text.strip(), "user": public_user(user), "ts": now_ts()}
    await db.cover_comments.insert_one(doc)
    doc.pop("_id", None)
    await db.covers.update_one({"cover_id": cover_id}, {"$inc": {"comments_count": 1}})
    await notify_user(c["user_id"], "comment", f"commented on \"{c['title']}\": {body.text.strip()[:60]}", user, cover_id)
    return doc


@api.post("/covers/{cover_id}/publish")
async def publish_cover(cover_id: str, user=Depends(current_user)):
    res = await db.covers.update_one({"cover_id": cover_id, "user_id": user["user_id"]}, {"$set": {"draft": False, "created_at": now_iso()}})
    if not res.matched_count:
        raise HTTPException(404, "Draft not found")
    return {"ok": True}


@api.post("/covers/{cover_id}/private")
async def make_cover_private(cover_id: str, user=Depends(current_user)):
    res = await db.covers.update_one({"cover_id": cover_id, "user_id": user["user_id"]}, {"$set": {"draft": True}})
    if not res.matched_count:
        raise HTTPException(404, "Cover not found")
    return {"ok": True}


@api.delete("/covers/{cover_id}")
async def delete_cover(cover_id: str, user=Depends(current_user)):
    q = {"cover_id": cover_id} if is_staff(user) else {"cover_id": cover_id, "user_id": user["user_id"]}
    res = await db.covers.update_one(q, {"$set": {"deleted": True}})
    if not res.matched_count:
        raise HTTPException(404, "Cover not found")
    return {"ok": True}


# ---------------- store (frames, entry effects, themes, cards, gifts, banners) ----------------
@api.get("/store")
async def list_store(type: Optional[str] = None, user=Depends(current_user)):
    q = {"deleted": {"$ne": True}, "type": {"$in": list(EQUIP_TYPES)}}
    if type in ITEM_TYPES:
        q["type"] = type
    return await db.store_items.find(q, {"_id": 0}).sort("created_at", -1).to_list(500)


@api.get("/banners")
async def list_banners(user=Depends(current_user)):
    return await db.store_items.find({"type": "banner", "deleted": {"$ne": True}}, {"_id": 0}).sort("created_at", -1).to_list(20)


async def broadcast_event(item_id: str, name: str, image: str = "", content: str = ""):
    text = (content.strip()[:300] or "Tap to see full details and rewards.")
    batch = []
    async for u in db.users.find({"role": {"$ne": "owner"}, "banned": {"$ne": True}}, {"_id": 0, "user_id": 1}):
        batch.append({"id": uuid.uuid4().hex, "user_id": u["user_id"], "type": "event", "title": name, "image": image, "text": text,
                      "ref": item_id, "from": None, "read": False, "ts": now_ts()})
        if len(batch) >= 1000:
            await db.notifications.insert_many(batch)
            batch = []
    if batch:
        await db.notifications.insert_many(batch)


@api.get("/banners/{item_id}")
async def get_banner(item_id: str, user=Depends(current_user)):
    b = await db.store_items.find_one({"item_id": item_id, "type": "banner", "deleted": {"$ne": True}}, {"_id": 0})
    if not b:
        raise HTTPException(404, "Event not found")
    return b


@api.get("/admin/store")
async def admin_store(user=Depends(current_user)):
    require_staff(user)
    return await db.store_items.find({"deleted": {"$ne": True}}, {"_id": 0}).sort("created_at", -1).to_list(500)


@api.post("/admin/store")
async def add_store_item(type: str = Form(...), name: str = Form(...), price: int = Form(0), image: UploadFile = File(...),
                         content: str = Form(""), link: str = Form(""), page_image: Optional[UploadFile] = File(None), days: int = Form(0), user=Depends(current_user)):
    require_staff(user)
    if type not in ITEM_TYPES:
        raise HTTPException(400, "Invalid item type")
    if price < 0:
        raise HTTPException(400, "Invalid price")
    url = await save_upload(image, "store", user["user_id"], "image/")
    doc = {"item_id": uuid.uuid4().hex, "type": type, "name": name.strip()[:40], "price": price, "image": url,
           "days": max(0, min(3650, int(days or 0))), "created_by": user["user_id"], "created_at": now_iso()}
    if type == "banner":
        doc.update({"content": content[:8000], "link": link.strip()[:500],
                    "page_image": await save_upload(page_image, "store", user["user_id"], "image/") if page_image is not None else ""})
        task = asyncio.create_task(broadcast_event(doc["item_id"], doc["name"], doc["image"], doc.get("content", "")))
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
    await db.store_items.insert_one(doc)
    doc.pop("_id", None)
    return doc


@api.delete("/admin/store/{item_id}")
async def delete_store_item(item_id: str, user=Depends(current_user)):
    require_staff(user)
    await db.store_items.update_one({"item_id": item_id}, {"$set": {"deleted": True}})
    return {"ok": True}


async def get_item(item_id: str) -> dict:
    item = await db.store_items.find_one({"item_id": item_id, "deleted": {"$ne": True}}, {"_id": 0})
    if not item or item["type"] not in EQUIP_TYPES:
        raise HTTPException(404, "Item not found")
    return item


@api.post("/store/{item_id}/buy")
async def buy_item(item_id: str, user=Depends(current_user)):
    item = await get_item(item_id)
    if item_id in user.get("owned", []):
        raise HTTPException(400, "Already owned")
    if user["role"] != "owner":
        res = await db.users.update_one({"user_id": user["user_id"], "coins": {"$gte": item["price"]}},
                                        {"$inc": {"coins": -item["price"]}, "$addToSet": {"owned": item_id}})
        if not res.modified_count:
            raise HTTPException(400, "Not enough coins")
    else:
        await db.users.update_one({"user_id": user["user_id"]}, {"$addToSet": {"owned": item_id}})
    await auto_equip(user["user_id"], item)
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    return me_view(me)


async def set_item_expiry(uid: str, item: dict):
    if item.get("days"):
        await db.users.update_one({"user_id": uid}, {"$pull": {"timed_items": {"item_id": item["item_id"]}}})
        await db.users.update_one({"user_id": uid}, {"$push": {"timed_items": {"item_id": item["item_id"], "type": item["type"], "exp": now_ts() + item["days"] * 86400}}})


async def expire_items():
    t = now_ts()
    async for u in db.users.find({"timed_items.exp": {"$lt": t}}, {"_id": 0, "user_id": 1, "timed_items": 1, "equipped": 1}):
        gone = [x for x in u["timed_items"] if x["exp"] < t]
        ids = [x["item_id"] for x in gone]
        unset = {f"equipped.{x['type']}": "" for x in gone if ((u.get("equipped") or {}).get(x["type"]) or {}).get("item_id") == x["item_id"]}
        upd = {"$pull": {"owned": {"$in": ids}, "timed_items": {"item_id": {"$in": ids}}}}
        if unset:
            upd["$unset"] = unset
        await db.users.update_one({"user_id": u["user_id"]}, upd)


async def auto_equip(uid: str, item: dict):
    await set_item_expiry(uid, item)
    if item.get("type") not in EQUIP_TYPES:
        return
    await db.users.update_one({"user_id": uid}, {"$set": {f"equipped.{item['type']}": {"item_id": item["item_id"], "url": item["image"]}}})
    if item["type"] == "theme":
        await db.rooms.update_one({"owner_id": uid}, {"$set": {"theme_url": item["image"]}})


@api.post("/store/{item_id}/equip")
async def equip_item(item_id: str, user=Depends(current_user)):
    item = await get_item(item_id)
    if item_id not in user.get("owned", []) and not is_staff(user):
        raise HTTPException(403, "Buy this item first")
    await db.users.update_one({"user_id": user["user_id"]}, {"$set": {f"equipped.{item['type']}": {"item_id": item_id, "url": item["image"]}}})
    if item["type"] == "theme":
        await db.rooms.update_one({"owner_id": user["user_id"]}, {"$set": {"theme_url": item["image"]}})
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    return me_view(me)


class UnequipIn(BaseModel):
    type: str


@api.post("/store/unequip")
async def unequip(body: UnequipIn, user=Depends(current_user)):
    if body.type not in EQUIP_TYPES:
        raise HTTPException(400, "Invalid type")
    await db.users.update_one({"user_id": user["user_id"]}, {"$unset": {f"equipped.{body.type}": ""}})
    if body.type == "theme":
        await db.rooms.update_one({"owner_id": user["user_id"]}, {"$set": {"theme_url": None}})
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    return me_view(me)

# ---------------- premium video entry effects (coins, 30 days) ----------------
VIDEO_ENTRIES = [
    {"id": "ventry1", "name": "Cosmic Lion", "price": 500000, "video": "/ventry/ventry1.mp4", "poster": "/ventry/ventry1.jpg"},
    {"id": "ventry2", "name": "Golden Horse", "price": 800000, "video": "/ventry/ventry2.mp4", "poster": "/ventry/ventry2.jpg"},
    {"id": "ventry3", "name": "Phoenix Queen", "price": 8000000, "video": "/ventry/ventry3.mp4", "poster": "/ventry/ventry3.jpg"},
    {"id": "ventry4", "name": "Fire Dragon", "price": 4000000, "video": "/ventry/ventry4.mp4", "poster": "/ventry/ventry4.jpg"},
    {"id": "ventry9", "name": "Ocean Surfer", "price": 1000000, "video": "/ventry/ventry9.mp4", "poster": "/ventry/ventry9.jpg"},
    {"id": "ventry8", "name": "Cyber Jet", "price": 1500000, "video": "/ventry/ventry8.mp4", "poster": "/ventry/ventry8.jpg"},
    {"id": "ventry5", "name": "Neon Supercar", "price": 2000000, "video": "/ventry/ventry5.mp4", "poster": "/ventry/ventry5.jpg"},
    {"id": "ventry6", "name": "Sky Phoenix", "price": 3000000, "video": "/ventry/ventry6.mp4", "poster": "/ventry/ventry6.jpg"},
    {"id": "ventry7", "name": "Spirit Lion", "price": 4000000, "video": "/ventry/ventry7.mp4", "poster": "/ventry/ventry7.jpg"},
]
VENTRY_DAYS = 30


def active_video_entry(u: dict) -> Optional[dict]:
    vid = u.get("video_entry_on")
    if not vid or (u.get("video_entries") or {}).get(vid, 0) <= now_ts():
        return None
    return next((v for v in VIDEO_ENTRIES if v["id"] == vid), None)


def video_entries_view(u: dict) -> dict:
    owned = u.get("video_entries") or {}
    items = [{**v, "days": VENTRY_DAYS, "expires_at": owned.get(v["id"]) if owned.get(v["id"], 0) > now_ts() else None} for v in VIDEO_ENTRIES]
    on = active_video_entry(u)
    return {"items": items, "equipped": on["id"] if on else None, "coins": u.get("coins", 0), "unlimited": u.get("role") == "owner"}


@api.get("/entry-effects")
async def list_video_entries(user=Depends(current_user)):
    return video_entries_view(user)


@api.post("/entry-effects/{eid}/buy")
async def buy_video_entry(eid: str, user=Depends(current_user)):
    item = next((v for v in VIDEO_ENTRIES if v["id"] == eid), None)
    if not item:
        raise HTTPException(404, "Entry effect not found")
    cur = (user.get("video_entries") or {}).get(eid, 0)
    expires = max(cur, now_ts()) + VENTRY_DAYS * 86400
    upd = {"$set": {f"video_entries.{eid}": expires, "video_entry_on": eid}}
    if user["role"] != "owner":
        res = await db.users.update_one({"user_id": user["user_id"], "coins": {"$gte": item["price"]}}, {**upd, "$inc": {"coins": -item["price"]}})
        if not res.modified_count:
            raise HTTPException(400, "Not enough coins")
    else:
        await db.users.update_one({"user_id": user["user_id"]}, upd)
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    return video_entries_view(me)


@api.post("/entry-effects/{eid}/equip")
async def equip_video_entry(eid: str, user=Depends(current_user)):
    if (user.get("video_entries") or {}).get(eid, 0) <= now_ts():
        raise HTTPException(403, "Buy this entry effect first")
    await db.users.update_one({"user_id": user["user_id"]}, {"$set": {"video_entry_on": eid}})
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    return video_entries_view(me)


@api.post("/entry-effects/unequip")
async def unequip_video_entry(user=Depends(current_user)):
    await db.users.update_one({"user_id": user["user_id"]}, {"$unset": {"video_entry_on": ""}})
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    return video_entries_view(me)




class SendItemIn(BaseModel):
    to_display_id: str


async def send_target(body: SendItemIn, user: dict) -> dict:
    target = await db.users.find_one({"display_id": body.to_display_id.strip()}, {"_id": 0, "password_hash": 0})
    if not target:
        raise HTTPException(404, "No user with this ID")
    if target["user_id"] == user["user_id"]:
        raise HTTPException(400, "Enter your friend's ID, not your own")
    return target


async def charge(user: dict, price: int):
    if user["role"] == "owner":
        return
    res = await db.users.update_one({"user_id": user["user_id"], "coins": {"$gte": price}}, {"$inc": {"coins": -price}})
    if not res.modified_count:
        raise HTTPException(400, "Not enough coins")


@api.post("/store/{item_id}/send")
async def send_store_item(item_id: str, body: SendItemIn, user=Depends(current_user)):
    item = await get_item(item_id)
    target = await send_target(body, user)
    if item_id in target.get("owned", []):
        raise HTTPException(400, f"{target.get('name')} already owns this item")
    await charge(user, item["price"])
    await db.users.update_one({"user_id": target["user_id"]}, {"$addToSet": {"owned": item_id}})
    await auto_equip(target["user_id"], item)
    await notify_user(target["user_id"], "store_gift", f"sent you \"{item['name']}\" from the Store. It is now active on your profile!", user)
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    return {"me": me_view(me), "to": public_user(target)}


@api.post("/entry-effects/{eid}/send")
async def send_video_entry(eid: str, body: SendItemIn, user=Depends(current_user)):
    item = next((v for v in VIDEO_ENTRIES if v["id"] == eid), None)
    if not item:
        raise HTTPException(404, "Entry effect not found")
    target = await send_target(body, user)
    await charge(user, item["price"])
    cur = (target.get("video_entries") or {}).get(eid, 0)
    await db.users.update_one({"user_id": target["user_id"]}, {"$set": {f"video_entries.{eid}": max(cur, now_ts()) + VENTRY_DAYS * 86400, "video_entry_on": eid}})
    await notify_user(target["user_id"], "store_gift", f"sent you the \"{item['name']}\" entry effect ({VENTRY_DAYS} days). It is now active!", user)
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    return {"view": video_entries_view(me), "to": public_user(target)}


class GrantIn(BaseModel):
    item_id: str


@api.post("/admin/users/{uid}/grant")
async def grant_item(uid: str, body: GrantIn, user=Depends(current_user)):
    require_owner(user)
    item = await get_item(body.item_id)
    if not await db.users.find_one({"user_id": uid}):
        raise HTTPException(404, "User not found")
    await db.users.update_one({"user_id": uid}, {"$addToSet": {"owned": body.item_id}})
    t = await db.users.find_one({"user_id": uid}, {"_id": 0})
    await notify_user(uid, "system", f"Owner sent you {item['type']} \"{item['name']}\". Equip it from Store.", user)
    return {"ok": True, "name": t.get("name")}


@api.post("/admin/users/{uid}/mute")
async def admin_mute(uid: str, body: FlagIn, user=Depends(current_user)):
    require_staff(user)
    t = await target_user(uid)
    if t.get("role") == "admin" and user["role"] != "owner":
        raise HTTPException(403, "Only owner can mute an official admin")
    await db.users.update_one({"user_id": uid}, {"$set": {"muted": body.value}})
    return {"ok": True, "muted": body.value}


# ---------------- Razorpay payments (coin recharge + VIP purchase/gift) ----------------
def rzp_client():
    kid, sec = os.environ.get("RAZORPAY_KEY_ID"), os.environ.get("RAZORPAY_KEY_SECRET")
    if not kid or not sec:
        raise HTTPException(503, "Payment gateway is not configured yet")
    import razorpay
    return razorpay.Client(auth=(kid, sec))


class PayOrderIn(BaseModel):
    kind: str = Field(pattern="^(coins|vip)$")
    pack: int = Field(default=0, ge=0)
    level: int = Field(default=0, ge=0, le=9)
    to_display_id: str = ""


@api.get("/pay/config")
async def pay_config(user=Depends(current_user)):
    return {"enabled": bool(os.environ.get("RAZORPAY_KEY_ID") and os.environ.get("RAZORPAY_KEY_SECRET")),
            "upi_id": SETTINGS.get("upi_id", ""), "upi_name": SETTINGS.get("upi_name", "") or "Your Voice",
            "packs": SETTINGS.get("recharge_packs", []),
            "vip_levels": [{k: v.get(k) for k in ("level", "price_inr", "bonus_coins", "daily_coins", "days", "badge", "frame", "entry", "card")} for v in SETTINGS.get("vip_levels", [])]}


@api.get("/users/by-display/{display_id}")
async def user_by_display(display_id: str, user=Depends(current_user)):
    u = await db.users.find_one({"display_id": display_id.strip()}, {"_id": 0, "password_hash": 0})
    if not u:
        raise HTTPException(404, "No user found with this ID")
    return public_user(u)


@api.post("/pay/order")
async def pay_order(body: PayOrderIn, user=Depends(current_user)):
    doc = await build_payment(body, user)
    client = rzp_client()
    order = await asyncio.to_thread(client.order.create, {"amount": doc["inr"] * 100, "currency": "INR", "receipt": uuid.uuid4().hex[:30],
                                                          "notes": {"user_id": user["user_id"], "kind": body.kind}})
    doc["order_id"] = order["id"]
    await db.payments.insert_one(doc)
    return {"order_id": order["id"], "amount": order["amount"], "currency": "INR", "key_id": os.environ["RAZORPAY_KEY_ID"],
            "name": user.get("name", ""), "email": user.get("email", "")}


class UpiPayIn(PayOrderIn):
    utr: str = Field(min_length=6, max_length=30, pattern=r"^[A-Za-z0-9]+$")


@api.post("/pay/upi")
async def pay_upi(body: UpiPayIn, user=Depends(current_user)):
    if not SETTINGS.get("upi_id"):
        raise HTTPException(503, "UPI payment is currently off")
    doc = await build_payment(body, user)
    utr = body.utr.strip().upper()
    if await db.payments.find_one({"utr": utr}):
        raise HTTPException(400, "This UTR/Transaction ID has already been submitted")
    if await db.payments.count_documents({"user_id": user["user_id"], "method": "upi", "status": "pending"}) >= 3:
        raise HTTPException(400, "You already have 3 payments waiting for verification, please wait")
    doc.update({"order_id": "upi_" + uuid.uuid4().hex[:16], "method": "upi", "utr": utr, "status": "pending"})
    await db.payments.insert_one(doc)
    doc.pop("_id", None)
    return doc


@api.get("/pay/mine")
async def my_payments(user=Depends(current_user)):
    return await db.payments.find({"user_id": user["user_id"]}, {"_id": 0}).sort("created_at", -1).limit(30).to_list(30)


@api.get("/dev/upi-payments")
async def dev_upi_payments(status: str = "pending", user=Depends(current_user)):
    require_developer(user)
    docs = await db.payments.find({"method": "upi", "status": status}, {"_id": 0}).sort("created_at", -1).limit(100).to_list(100)
    us = await users_by_ids([d["user_id"] for d in docs] + [d.get("to_user_id") for d in docs])
    return [{**d, "user": public_user(us.get(d["user_id"])), "to": public_user(us.get(d.get("to_user_id")))} for d in docs]


@api.post("/dev/upi-payments/{order_id}/{action}")
async def dev_upi_action(order_id: str, action: str, user=Depends(current_user)):
    require_developer(user)
    if action not in ("approve", "reject"):
        raise HTTPException(400, "Invalid action")
    if action == "reject":
        p = await db.payments.find_one_and_update({"order_id": order_id, "method": "upi", "status": "pending"}, {"$set": {"status": "rejected"}})
        if not p:
            raise HTTPException(404, "Pending payment not found")
        await notify_user(p["user_id"], "wallet", f"UPI payment (UTR {p['utr']}) was rejected. Please submit again with the correct UTR")
        return {"ok": True}
    if not await fulfill_payment(order_id, "upi:" + order_id, "pending"):
        raise HTTPException(404, "Pending payment not found")
    return {"ok": True}


async def build_payment(body: PayOrderIn, user: dict) -> dict:
    doc = {"user_id": user["user_id"], "kind": body.kind, "status": "created", "created_at": now_iso()}
    if body.kind == "coins":
        packs = SETTINGS.get("recharge_packs", [])
        if body.pack >= len(packs):
            raise HTTPException(400, "Invalid pack")
        p = packs[body.pack]
        doc.update({"inr": p["inr"], "coins": p["coins"], "to_user_id": user["user_id"]})
    else:
        v = next((x for x in SETTINGS.get("vip_levels", []) if x["level"] == body.level), None)
        if not v or not v.get("price_inr"):
            raise HTTPException(400, "Rupee price is not set for this VIP")
        to = user
        if body.to_display_id.strip():
            to = await db.users.find_one({"display_id": body.to_display_id.strip()}, {"_id": 0})
            if not to:
                raise HTTPException(404, "No user found with this ID")
        doc.update({"inr": v["price_inr"], "level": body.level, "days": v.get("days") or VIP_DAYS, "bonus_coins": v.get("bonus_coins", 0),
                    "to_user_id": to["user_id"], "gift": to["user_id"] != user["user_id"]})
    return doc


def vip_slot_url(v: Optional[dict], lv: int, slot: str) -> str:
    if v and v.get(slot):
        return v[slot]
    return f"/vip/orn{max(3, min(9, lv))}.webp" if slot == "frame" and lv else ""


async def apply_vip(to_id: str, level: int, days: int, bonus: int, from_user: Optional[dict] = None):
    u = await db.users.find_one({"user_id": to_id}, {"_id": 0})
    cur = u.get("vip_level", 0) if vip_alive(u) else 0
    lv = max(cur, level)
    base = max(u.get("vip_expires_at") or 0, now_ts())
    upd = {"vip": True, "vip_level": lv, "vip_expires_at": base + days * 86400, "vip_reminded": [], f"vip_owned.{lv}": base + days * 86400}
    v = next((x for x in SETTINGS.get("vip_levels", []) if x["level"] == lv), {})
    for slot in ("frame", "entry", "card"):
        if vip_slot_url(v, lv, slot):
            upd[f"equipped.{slot}"] = {"item_id": f"vip{lv}", "url": vip_slot_url(v, lv, slot)}
    await db.users.update_one({"user_id": to_id}, {"$set": upd, "$inc": {"coins": bonus}})
    if from_user and from_user["user_id"] != to_id:
        await official_dm(to_id, f"{from_user['name']} gifted you VIP {level} ({days} days) + {bonus} bonus coins!")
        await notify_user(to_id, "gift", f"gifted you VIP {level} for {days} days", from_user)


async def fulfill_payment(order_id: str, payment_id: str, from_status: str = "created"):
    p = await db.payments.find_one_and_update({"order_id": order_id, "status": from_status},
                                              {"$set": {"status": "paid", "payment_id": payment_id, "paid_at": now_iso()}}, return_document=True)
    if not p:
        return False
    if p["kind"] == "coins":
        await db.users.update_one({"user_id": p["user_id"]}, {"$inc": {"coins": p["coins"]}})
        await notify_user(p["user_id"], "wallet", f"Your account recharged {p['coins']:,} coins on {ist_stamp()} (₹{p['inr']}), and they have been credited")
    else:
        buyer = await db.users.find_one({"user_id": p["user_id"]}, {"_id": 0})
        await apply_vip(p["to_user_id"], p["level"], p["days"], p.get("bonus_coins", 0), buyer)
        await notify_user(p["user_id"], "system", f"VIP {p['level']} {'gift sent' if p.get('gift') else 'activated'} (₹{p['inr']})")
    return True


class PayVerifyIn(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


@api.post("/pay/verify")
async def pay_verify(body: PayVerifyIn, user=Depends(current_user)):
    p = await db.payments.find_one({"order_id": body.razorpay_order_id, "user_id": user["user_id"]}, {"_id": 0})
    if not p:
        raise HTTPException(404, "Order not found")
    msg = f"{body.razorpay_order_id}|{body.razorpay_payment_id}".encode()
    secret = os.environ.get("RAZORPAY_KEY_SECRET")
    if not secret:
        raise HTTPException(503, "Payment gateway is not configured yet")
    expected = hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, body.razorpay_signature):
        raise HTTPException(400, "Payment could not be verified")
    await fulfill_payment(body.razorpay_order_id, body.razorpay_payment_id)
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    return {"ok": True, "me": me_view(me)}


@api.post("/pay/webhook")
async def pay_webhook(request: Request):
    secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET")
    raw = await request.body()
    sig = request.headers.get("x-razorpay-signature", "")
    if not secret or not hmac.compare_digest(hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest(), sig):
        raise HTTPException(400, "Invalid signature")
    ev = json.loads(raw)
    if ev.get("event") in ("payment.captured", "order.paid"):
        pay = ev.get("payload", {}).get("payment", {}).get("entity", {})
        if pay.get("order_id"):
            await fulfill_payment(pay["order_id"], pay.get("id", ""))
    return {"ok": True}


# ---------------- wallet recharge (request -> owner approves) ----------------
RECHARGE_PACKS = [1000, 5000, 10000, 50000, 100000]


class RechargeIn(BaseModel):
    coins: int
    note: str = Field(default="", max_length=200)


@api.get("/recharge/packs")
async def recharge_packs():
    return RECHARGE_PACKS


@api.post("/recharge")
async def request_recharge(body: RechargeIn, user=Depends(current_user)):
    if body.coins not in RECHARGE_PACKS:
        raise HTTPException(400, "Invalid pack")
    doc = {"id": uuid.uuid4().hex, "user_id": user["user_id"], "coins": body.coins, "note": body.note, "status": "pending", "ts": now_ts()}
    await db.recharge_requests.insert_one(doc)
    doc.pop("_id", None)
    return doc


@api.get("/recharge/mine")
async def my_recharges(user=Depends(current_user)):
    return await db.recharge_requests.find({"user_id": user["user_id"]}, {"_id": 0}).sort("ts", -1).limit(50).to_list(50)


@api.get("/admin/recharge")
async def admin_recharges(user=Depends(current_user)):
    require_owner(user)
    docs = await db.recharge_requests.find({"status": "pending"}, {"_id": 0}).sort("ts", 1).to_list(200)
    us = await users_by_ids([d["user_id"] for d in docs])
    return [{**d, "user": public_user(us.get(d["user_id"]))} for d in docs]


@api.post("/admin/recharge/{rid}/{action}")
async def handle_recharge(rid: str, action: str, user=Depends(current_user)):
    require_owner(user)
    if action not in ("approve", "reject"):
        raise HTTPException(400, "Invalid action")
    r = await db.recharge_requests.find_one_and_update({"id": rid, "status": "pending"}, {"$set": {"status": action + "d"}})
    if not r:
        raise HTTPException(404, "Request not found")
    if action == "approve":
        await db.users.update_one({"user_id": r["user_id"]}, {"$inc": {"coins": r["coins"]}})
        await notify_user(r["user_id"], "wallet", f"Your account recharged {r['coins']:,} coins on {ist_stamp()}, and they have been credited")
    else:
        await notify_user(r["user_id"], "wallet", f"Your recharge request of {r['coins']:,} coins was rejected")
    return {"ok": True}



# ---------------- developer panel (official owner only) ----------------
class LevelCfg(BaseModel):
    level: int = Field(ge=1, le=100)
    required: int = Field(default=0, ge=0)
    reward: int = Field(default=0, ge=0)
    price: int = Field(default=0, ge=0)
    badge: str = ""
    frame: str = ""
    entry: str = ""
    card: str = ""
    price_inr: int = Field(default=0, ge=0, le=1_000_000)
    bonus_coins: int = Field(default=0, ge=0, le=100_000_000)
    daily_coins: int = Field(default=0, ge=0, le=100_000_000)
    days: int = Field(default=30, ge=1, le=3650)


class RechargePack(BaseModel):
    inr: int = Field(ge=1, le=1_000_000)
    coins: int = Field(ge=1, le=1_000_000_000)


class DevSettings(BaseModel):
    welcome_coins: int = Field(ge=0, le=10_000_000)
    welcome_message: str = Field(default="", max_length=500)
    welcome_frame: str = ""
    welcome_entry: str = ""
    welcome_ventry: str = ""
    welcome_ventry_days: int = Field(default=7, ge=1, le=365)
    diamond_pct: Optional[int] = Field(default=None, ge=0, le=100)
    withdraw_enabled: Optional[bool] = None
    withdraw_rate: Optional[int] = Field(default=None, ge=1, le=1_000_000_000)
    withdraw_min_inr: Optional[int] = Field(default=None, ge=1, le=10_000_000)
    withdraw_daily_max: Optional[int] = Field(default=None, ge=0, le=100_000_000)
    vip_levels: list[LevelCfg]
    wealth_levels: list[LevelCfg]
    charm_levels: list[LevelCfg]
    recharge_packs: Optional[list[RechargePack]] = None
    reaction_price: Optional[int] = Field(default=None, ge=0, le=1_000_000)
    upi_id: Optional[str] = Field(default=None, max_length=80)
    upi_name: Optional[str] = Field(default=None, max_length=60)


@api.get("/dev/settings")
async def dev_settings(user=Depends(current_user)):
    require_developer(user)
    return SETTINGS


@api.put("/dev/settings")
async def save_dev_settings(body: DevSettings, user=Depends(current_user)):
    require_developer(user)
    data = {k: v for k, v in body.model_dump().items() if v is not None}
    if "upi_id" in data:
        data["upi_id"] = data["upi_id"].strip()
    data["vip_levels"] = sorted([v for v in data["vip_levels"] if 1 <= v["level"] <= 9], key=lambda v: v["level"])
    SETTINGS.update(data)
    await db.app_settings.update_one({"key": "global"}, {"$set": data}, upsert=True)
    return SETTINGS


BOT_DOMAINS = {"starvibe.app", "test.com", "x.com", "example.com", "example.org"}


def is_bot_user(u: dict) -> bool:
    if u.get("role") == "owner" or (u.get("email") or "").lower() in OWNER_EMAILS:
        return False
    email = (u.get("email") or "").lower()
    dom = email.rsplit("@", 1)[-1]
    return dom in BOT_DOMAINS or dom in TEMP_EMAIL_DOMAINS or (u.get("name") or "").startswith("TEST_") or email.startswith("test_")


class ResetIn(BaseModel):
    confirm: str


@api.post("/dev/reset-app")
async def dev_reset_app(body: ResetIn, user=Depends(current_user)):
    require_developer(user)
    if body.confirm != "RESET":
        raise HTTPException(400, "Type RESET to confirm")
    bots = [u["user_id"] async for u in db.users.find({}, {"_id": 0}) if is_bot_user(u)]
    pins = SETTINGS.get("pinned_rooms", PINNED_ROOMS)
    rooms = await db.rooms.delete_many({"owner_id": {"$in": bots}, "display_id": {"$nin": pins}})
    for c in ("user_sessions", "notifications", "devices", "room_presence", "checkins", "covers"):
        await db[c].delete_many({"user_id": {"$in": bots}})
    await db.dms.delete_many({"$or": [{"from_id": {"$in": bots}}, {"to_id": {"$in": bots}}]})
    await db.follows.delete_many({"$or": [{"follower_id": {"$in": bots}}, {"following_id": {"$in": bots}}]})
    await db.families.update_many({}, {"$pull": {"members": {"$in": bots}, "requests": {"$in": bots}, "co_captains": {"$in": bots}}})
    await db.users.delete_many({"user_id": {"$in": bots}})
    await db.users.update_many({}, {"$set": {"coins": 0, "diamonds": 0, "exp": 0, "charm": 0, "active_exp": 0, "cp_points": 0, "owned": [], "equipped": {},
                                             "video_entries": {}, "cp_items": {}, "vip_level": 0, "vip_expires_at": None, "vip_reminded": []},
                                    "$unset": {"video_entry_on": "", "bubble": "", "vip_daily_day": ""}})
    await db.users.update_many({"role": {"$ne": "owner"}}, {"$set": {"vip": False}})
    await db.rooms.update_many({}, {"$set": {"heat": 0, "points": {}, "treasure_gift": 0, "treasure_opened": 0}})
    for c in ("gift_logs", "wallet_logs", "game_bets", "game_rounds", "sheep_matches", "gift_pools", "checkins", "treasure_boxes"):
        await db[c].delete_many({})
    GAME_BIG_WIN.clear()
    _TOP3["ts"] = 0
    for rid in list(ROOM_SOCKETS.keys()):
        await notify(rid)
    return {"ok": True, "bots_deleted": len(bots), "rooms_deleted": rooms.deleted_count, "users_reset": await db.users.count_documents({})}


@api.post("/dev/upload")
async def dev_upload(image: UploadFile = File(...), user=Depends(current_user)):
    require_developer(user)
    return {"url": await save_upload(image, "dev", user["user_id"], "image/")}


@api.get("/vip/levels")
async def vip_levels(user=Depends(current_user)):
    return SETTINGS.get("vip_levels", [])


@api.post("/vip/{level}/buy")
async def buy_vip(level: int, user=Depends(current_user)):
    if user["role"] != "owner":
        raise HTTPException(403, "VIP cannot be bought with coins")
    v = next((x for x in SETTINGS.get("vip_levels", []) if x["level"] == level), None)
    if not v:
        raise HTTPException(404, "VIP level not found")
    cur = user.get("vip_level", 0) if vip_alive(user) else 0
    if level < cur and user["role"] != "owner":
        raise HTTPException(400, "You already have a higher VIP level")
    exp = user.get("vip_expires_at") or 0
    base = max(exp, now_ts())
    upd = {"vip": True, "vip_level": level, "vip_expires_at": base + VIP_DAYS * 86400, "vip_reminded": []}
    for k in ("frame", "entry", "card"):
        if v.get(k):
            upd[f"equipped.{k}"] = {"item_id": f"vip{level}", "url": v[k]}
    if user["role"] != "owner":
        res = await db.users.update_one({"user_id": user["user_id"], "coins": {"$gte": v["price"]}}, {"$inc": {"coins": -v["price"]}, "$set": upd})
        if not res.modified_count:
            raise HTTPException(400, "Not enough coins")
    else:
        await db.users.update_one({"user_id": user["user_id"]}, {"$set": upd})
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    return me_view(me)



async def vip_sweep():
    t = now_ts()
    base = {"role": {"$ne": "owner"}, "vip_expires_at": {"$gt": t}}
    for days in (1, 3):
        q = {**base, "vip_expires_at": {"$gt": t, "$lte": t + days * 86400}, "vip_reminded": {"$ne": days}}
        async for u in db.users.find(q, {"_id": 0, "user_id": 1, "vip_level": 1}):
            await db.users.update_one({"user_id": u["user_id"]}, {"$addToSet": {"vip_reminded": {"$each": [d for d in (1, 3) if d >= days]}}})
            lv = f"VIP {u['vip_level']}" if u.get("vip_level") else "VIP"
            await official_dm(u["user_id"], f"Reminder: your {lv} expires in {days} day(s). Renew from Store > VIP to get 30 more days.")
            await notify_user(u["user_id"], "system", f"Your {lv} expires in {days} day{'s' if days > 1 else ''}. Renew from Store > VIP")
    q = {"role": {"$ne": "owner"}, "vip_expires_at": {"$lte": t}, "$or": [{"vip": True}, {"vip_level": {"$gt": 0}}]}
    async for u in db.users.find(q, {"_id": 0, "user_id": 1, "vip_level": 1, "equipped": 1}):
        unset = {f"equipped.{k}": "" for k, v in (u.get("equipped") or {}).items() if str((v or {}).get("item_id", "")).startswith("vip")}
        op = {"$set": {"vip": False, "vip_level": 0, "vip_reminded": []}}
        if unset:
            op["$unset"] = unset
        await db.users.update_one({"user_id": u["user_id"]}, op)
        await official_dm(u["user_id"], "Your VIP has expired. Get it again from Store > VIP to restore your VIP benefits.")
        await notify_user(u["user_id"], "system", "Your VIP has expired. Renew from Store > VIP")


@api.post("/cron/vip")
async def cron_vip(request: Request):
    # Cron endpoints must ack 2xx immediately; enqueue/background the actual work.
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer ") or not secrets.compare_digest(auth[7:], os.environ["WEBHOOK_CRON_SECRET"]):
        raise HTTPException(401, "Unauthorized")
    try:
        raw = await request.body()
        body = json.loads(raw) if raw.strip() else {}
    except Exception:
        raise HTTPException(400, "Invalid body")
    run_id = request.headers.get("x-webhook-id") or (body or {}).get("run_id") or uuid.uuid4().hex
    try:
        await db.cron_runs.insert_one({"run_id": run_id, "name": "vip", "ts": now_ts()})
    except Exception:
        return {"ok": True, "duplicate": True}
    task = asyncio.create_task(vip_sweep())
    asyncio.create_task(ref_event_payout())
    _bg_tasks.add(task)
    task.add_done_callback(lambda t: (_bg_tasks.discard(t), t.exception() and logger.error(f"vip_sweep failed: {t.exception()}")))
    return {"ok": True}


_bg_tasks: set = set()


# ---------------- leaderboard ----------------
IST = timezone(timedelta(hours=5, minutes=30))


@api.get("/leaderboard")
async def leaderboard(kind: str = Query("wealth"), period: str = Query("all"), user=Depends(current_user)):
    if kind not in ("wealth", "charm", "room") or period not in ("daily", "weekly", "all"):
        raise HTTPException(400, "Invalid leaderboard")
    if kind == "room":
        return await room_leaderboard(period)
    if period == "all":
        field = "exp" if kind == "wealth" else "charm"
        docs = await db.users.find({field: {"$gt": 0}, "banned": {"$ne": True}}, {"_id": 0, "password_hash": 0}).sort(field, -1).limit(20).to_list(20)
        return [{"user": public_user(d), "value": d.get(field, 0)} for d in docs]
    now = datetime.now(IST)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "weekly":
        start -= timedelta(days=now.weekday())
    key = "$from_id" if kind == "wealth" else "$to_id"
    rows = await db.gift_logs.aggregate([{"$match": {"ts": {"$gte": start.timestamp()}}}, {"$group": {"_id": key, "value": {"$sum": "$total"}}},
                                         {"$sort": {"value": -1}}, {"$limit": 25}]).to_list(25)
    us = await users_by_ids([r["_id"] for r in rows])
    return [{"user": public_user(us[r["_id"]]), "value": r["value"]} for r in rows if r["_id"] in us and not us[r["_id"]].get("banned")][:20]


async def room_leaderboard(period: str) -> list:
    if period == "all":
        rooms = await db.rooms.find({"heat": {"$gt": 0}}, {"_id": 0}).sort("heat", -1).limit(20).to_list(20)
        vals = {r["room_id"]: r.get("heat", 0) for r in rooms}
    else:
        now = datetime.now(IST)
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if period == "weekly":
            start -= timedelta(days=now.weekday())
        rows = await db.gift_logs.aggregate([{"$match": {"ts": {"$gte": start.timestamp()}, "room_id": {"$ne": None}}}, {"$group": {"_id": "$room_id", "value": {"$sum": "$total"}}},
                                             {"$sort": {"value": -1}}, {"$limit": 20}]).to_list(20)
        vals = {r["_id"]: r["value"] for r in rows}
        rooms = await db.rooms.find({"room_id": {"$in": list(vals)}}, {"_id": 0}).to_list(20)
    owners = await users_by_ids([r["owner_id"] for r in rooms])
    out = [{"room": room_card(r, owners, 0), "value": vals.get(r["room_id"], 0)} for r in rooms]
    return sorted(out, key=lambda x: -x["value"])


# ---------------- daily check-in ----------------
CHECKIN_COINS = 100
CHECKIN_EXP = 20


def ist_stamp() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M")


def ist_day() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


@api.get("/checkin")
async def checkin_status(user=Depends(current_user)):
    day = ist_day()
    done = bool(await db.checkins.find_one({"user_id": user["user_id"], "day": day}))
    total = await db.checkins.count_documents({"user_id": user["user_id"]})
    return {"day": day, "checked_today": done, "total_days": total, "coins": CHECKIN_COINS, "exp": CHECKIN_EXP}


@api.post("/checkin")
async def do_checkin(user=Depends(current_user)):
    day = ist_day()
    try:
        await db.checkins.insert_one({"user_id": user["user_id"], "day": day, "ts": now_ts()})
    except Exception:
        raise HTTPException(400, "Already checked in today, come back tomorrow")
    await db.users.update_one({"user_id": user["user_id"]}, {"$inc": {"active_exp": CHECKIN_EXP}})
    reward = await checkin_reward(user)
    await db.checkins.update_one({"user_id": user["user_id"], "day": day}, {"$set": {"reward": reward}})
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    total = await db.checkins.count_documents({"user_id": user["user_id"]})
    return {"ok": True, "coins": reward.get("coins", 0), "exp": CHECKIN_EXP, "reward": reward, "total_days": total, "me": me_view(me)}


# random daily reward: (kind, weight)
CHECKIN_TABLE = [("frame", 30), ("entry", 25), ("card", 25), ("vip1", 13), ("vip2", 7)]
CHECKIN_ENTRY_DAYS = 3
CHECKIN_COIN_OPTIONS = [50, 100, 200, 500]
CHECKIN_VIP_DAYS = 3


async def checkin_reward(user: dict) -> dict:
    uid = user["user_id"]
    kind = random.choices([k for k, _ in CHECKIN_TABLE], weights=[w for _, w in CHECKIN_TABLE])[0]
    if kind in ("vip1", "vip2"):
        lv = int(kind[-1])
        await apply_vip(uid, lv, CHECKIN_VIP_DAYS, 0)
        await db.users.update_one({"user_id": uid}, {"$set": {"vip_reminded": []}})
        return {"kind": "vip", "level": lv, "days": CHECKIN_VIP_DAYS, "image": ""}
    if kind in ("frame", "card"):
        items = await db.store_items.find({"type": kind, "deleted": {"$ne": True}, "item_id": {"$nin": user.get("owned", [])}}, {"_id": 0}).to_list(200)
        if items:
            it = random.choice(items)
            await db.users.update_one({"user_id": uid}, {"$addToSet": {"owned": it["item_id"]}, "$set": {f"equipped.{kind}": {"item_id": it["item_id"], "url": it["image"]}}})
            return {"kind": kind, "item_id": it["item_id"], "name": it["name"], "image": it["image"]}
        kind = "entry"
    if kind == "entry":
        ve = random.choice(VIDEO_ENTRIES)
        await grant_cp_item(uid, ve["id"], CHECKIN_ENTRY_DAYS)
        await db.users.update_one({"user_id": uid}, {"$set": {"video_entry_on": ve["id"]}})
        return {"kind": "entry", "item_id": ve["id"], "name": ve["name"], "image": ve["poster"], "days": CHECKIN_ENTRY_DAYS}
    if kind in ("frame", "card"):
        items = await db.store_items.find({"type": kind, "deleted": {"$ne": True}, "item_id": {"$nin": user.get("owned", [])}}, {"_id": 0}).to_list(200)
        if items:
            it = random.choice(items)
            upd = {"$addToSet": {"owned": it["item_id"]}}
            if not (user.get("equipped") or {}).get(kind):
                upd["$set"] = {f"equipped.{kind}": {"item_id": it["item_id"], "url": it["image"]}}
            await db.users.update_one({"user_id": uid}, upd)
            return {"kind": kind, "item_id": it["item_id"], "name": it["name"], "image": it["image"]}
    if kind == "none":
        return {"kind": "none"}
    coins = random.choice(CHECKIN_COIN_OPTIONS)
    await db.users.update_one({"user_id": uid}, {"$inc": {"coins": coins}})
    return {"kind": "coins", "coins": coins}


# ---------------- families ----------------
class FamilyIn(BaseModel):
    name: str = Field(min_length=2, max_length=30)
    slogan: str = Field(default="", max_length=100)


async def family_view(f: dict, me_id: str) -> dict:
    us = await users_by_ids([f["owner_id"]] + f.get("members", []) + f.get("requests", []))
    role = "owner" if f["owner_id"] == me_id else "co_captain" if me_id in f.get("co_captains", []) else "member" if me_id in f.get("members", []) else None
    day = ist_day()
    checked = [c["user_id"] for c in await db.family_checkins.find({"family_id": f["family_id"], "day": day}, {"_id": 0, "user_id": 1}).to_list(1000)]
    return {"family_id": f["family_id"], "name": f["name"], "slogan": f.get("slogan", ""), "avatar": f.get("avatar", ""), "announcement": f.get("announcement", ""),
            "display_id": f.get("display_id") or f["family_id"][:6], "owner": public_user(us.get(f["owner_id"])),
            "co_captains": f.get("co_captains", []), "members": [public_user(us[i]) for i in f.get("members", []) if i in us],
            "requests": [public_user(us[i]) for i in f.get("requests", []) if i in us] if role in ("owner", "co_captain") else [],
            "requested": me_id in f.get("requests", []), "my_role": role, "count": len(f.get("members", [])),
            "heat": f.get("heat", 0), "checked_ids": checked, "checked_in": me_id in checked, "bonus_today": f.get("bonus_day") == day,
            "checkin": {"coins": FAM_CHECKIN_COINS, "heat": FAM_CHECKIN_HEAT, "bonus": FAM_GROUP_BONUS}}


FAM_CHECKIN_COINS, FAM_CHECKIN_HEAT, FAM_GROUP_BONUS = 50, 10, 100


@api.get("/families/ranking")
async def family_ranking(user=Depends(current_user)):
    docs = await db.families.find({}, {"_id": 0}).sort([("heat", -1), ("created_at", 1)]).limit(50).to_list(50)
    owners = await users_by_ids([d["owner_id"] for d in docs])
    return [{"family_id": d["family_id"], "name": d["name"], "slogan": d.get("slogan", ""), "heat": d.get("heat", 0), "avatar": d.get("avatar", ""),
             "count": len(d.get("members", [])), "owner": public_user(owners.get(d["owner_id"]))} for d in docs]


@api.post("/families/{fid}/checkin")
async def family_checkin(fid: str, user=Depends(current_user)):
    f = await get_family(fid)
    uid = user["user_id"]
    if uid not in f.get("members", []):
        raise HTTPException(403, "Join a family first")
    day = ist_day()
    try:
        await db.family_checkins.insert_one({"family_id": fid, "user_id": uid, "day": day, "ts": now_ts()})
    except Exception:
        raise HTTPException(400, "Family check-in already done today")
    await db.users.update_one({"user_id": uid}, {"$inc": {"coins": FAM_CHECKIN_COINS}})
    f = await db.families.find_one_and_update({"family_id": fid}, {"$inc": {"heat": FAM_CHECKIN_HEAT}}, return_document=True, projection={"_id": 0})
    checked = [c["user_id"] for c in await db.family_checkins.find({"family_id": fid, "day": day}, {"_id": 0, "user_id": 1}).to_list(1000)]
    bonus = 0
    if f.get("bonus_day") == day:
        await db.users.update_one({"user_id": uid}, {"$inc": {"coins": FAM_GROUP_BONUS}})
        bonus = FAM_GROUP_BONUS
    elif len(checked) * 2 > len(f.get("members", [])):
        won = await db.families.find_one_and_update({"family_id": fid, "bonus_day": {"$ne": day}}, {"$set": {"bonus_day": day}})
        if won:
            checked = [c["user_id"] for c in await db.family_checkins.find({"family_id": fid, "day": day}, {"_id": 0, "user_id": 1}).to_list(1000)]
            await db.users.update_many({"user_id": {"$in": checked}}, {"$inc": {"coins": FAM_GROUP_BONUS}})
            bonus = FAM_GROUP_BONUS
            for m in f.get("members", []):
                await notify_user(m, "family", f"Family {f['name']}: more than half the members checked in! Everyone who checked in gets +{FAM_GROUP_BONUS} bonus coins")
    f = await get_family(fid)
    return {"ok": True, "coins": FAM_CHECKIN_COINS, "heat": FAM_CHECKIN_HEAT, "bonus": bonus, "family": await family_view(f, uid)}


async def get_family(fid: str) -> dict:
    f = await db.families.find_one({"family_id": fid}, {"_id": 0})
    if not f:
        raise HTTPException(404, "Family not found")
    return f


@api.get("/families")
async def list_families(user=Depends(current_user)):
    docs = await db.families.find({}, {"_id": 0}).limit(100).to_list(100)
    docs.sort(key=lambda f: len(f.get("members", [])), reverse=True)
    return [await family_view(f, user["user_id"]) for f in docs]


@api.get("/families/mine")
async def my_family(user=Depends(current_user)):
    f = await db.families.find_one({"members": user["user_id"]}, {"_id": 0})
    return await family_view(f, user["user_id"]) if f else {}


@api.post("/families")
async def create_family(body: FamilyIn, user=Depends(current_user)):
    if await db.families.find_one({"members": user["user_id"]}):
        raise HTTPException(400, "You are already in a family")
    f = {"family_id": uuid.uuid4().hex, "name": body.name.strip(), "slogan": body.slogan.strip(), "owner_id": user["user_id"],
         "co_captains": [], "members": [user["user_id"]], "requests": [], "created_at": now_iso()}
    await db.families.insert_one(f)
    return await family_view(f, user["user_id"])


@api.get("/families/{fid}")
async def family_detail(fid: str, user=Depends(current_user)):
    return await family_view(await get_family(fid), user["user_id"])


@api.post("/families/{fid}/join")
async def join_family(fid: str, user=Depends(current_user)):
    f = await get_family(fid)
    if await db.families.find_one({"members": user["user_id"]}):
        raise HTTPException(400, "You are already in a family")
    await db.families.update_one({"family_id": fid}, {"$addToSet": {"requests": user["user_id"]}})
    for mid in {f["owner_id"], *f.get("co_captains", [])}:
        await notify_user(mid, "family", f"wants to join your family {f['name']}. Tap the name to approve.", user, fid)
    return {"ok": True}


@api.post("/families/{fid}/requests/{uid}/{action}")
async def family_request(fid: str, uid: str, action: str, user=Depends(current_user)):
    f = await get_family(fid)
    if user["user_id"] != f["owner_id"] and user["user_id"] not in f.get("co_captains", []):
        raise HTTPException(403, "Only family owner / co-captain can approve")
    if uid not in f.get("requests", []):
        raise HTTPException(404, "Request not found")
    if action == "approve":
        if await db.families.find_one({"members": uid}):
            await db.families.update_one({"family_id": fid}, {"$pull": {"requests": uid}})
            raise HTTPException(400, "User already joined another family")
        await db.families.update_one({"family_id": fid}, {"$pull": {"requests": uid}, "$addToSet": {"members": uid}})
        await notify_user(uid, "family", f"approved your request. Welcome to family {f['name']}!", user, fid)
    else:
        await db.families.update_one({"family_id": fid}, {"$pull": {"requests": uid}})
        await notify_user(uid, "family", f"declined your request to join family {f['name']}", user, fid)
    await db.notifications.update_many({"type": "family", "ref": fid, "from.user_id": uid, "text": {"$regex": "wants to join"}}, {"$set": {"handled": action}})
    return await family_view(await get_family(fid), user["user_id"])


@api.post("/families/{fid}/cocaptain/{uid}")
async def toggle_cocaptain(fid: str, uid: str, user=Depends(current_user)):
    f = await get_family(fid)
    if user["user_id"] != f["owner_id"]:
        raise HTTPException(403, "Only family owner can set co-captain")
    if uid not in f["members"] or uid == f["owner_id"]:
        raise HTTPException(400, "Invalid member")
    op = "$pull" if uid in f.get("co_captains", []) else "$addToSet"
    await db.families.update_one({"family_id": fid}, {op: {"co_captains": uid}})
    await notify_user(uid, "family", f"{'removed you as' if op == '$pull' else 'made you'} co-captain of family {f['name']}", user, fid)
    return await family_view(await get_family(fid), user["user_id"])


@api.post("/families/{fid}/leave")
async def leave_family(fid: str, user=Depends(current_user)):
    f = await get_family(fid)
    if f["owner_id"] == user["user_id"]:
        raise HTTPException(400, "Owner cannot leave the family")
    await db.families.update_one({"family_id": fid}, {"$pull": {"members": user["user_id"], "co_captains": user["user_id"]}})
    await notify_user(f["owner_id"], "family", f"left your family {f['name']}", user, fid)
    return {"ok": True}


def fam_manager(f: dict, user: dict) -> bool:
    return user["user_id"] == f["owner_id"] or user["user_id"] in f.get("co_captains", [])


@api.post("/families/{fid}/edit")
async def edit_family(fid: str, name: str = Form(""), slogan: str = Form(None), announcement: str = Form(None),
                      avatar: Optional[UploadFile] = File(None), user=Depends(current_user)):
    f = await get_family(fid)
    if not fam_manager(f, user):
        raise HTTPException(403, "Only family owner / co-captain can edit")
    upd = {}
    if name.strip():
        if not 2 <= len(name.strip()) <= 30:
            raise HTTPException(400, "Family name must be 2-30 characters")
        upd["name"] = name.strip()
    if slogan is not None:
        upd["slogan"] = slogan.strip()[:100]
    if announcement is not None:
        upd["announcement"] = announcement.strip()[:300]
    if avatar is not None and avatar.filename:
        upd["avatar"] = await save_upload(avatar, "family", fid, "image/")
    if upd:
        await db.families.update_one({"family_id": fid}, {"$set": upd})
    return await family_view(await get_family(fid), user["user_id"])


@api.get("/families/{fid}/covers")
async def family_covers(fid: str, user=Depends(current_user)):
    f = await get_family(fid)
    docs = await db.covers.find({"user_id": {"$in": f.get("members", [])}, "deleted": {"$ne": True}, "draft": {"$ne": True}}, {"_id": 0}).sort("created_at", -1).limit(60).to_list(60)
    return await cover_views(docs, user)


@api.get("/families/{fid}/checkin-ranking")
async def family_checkin_ranking(fid: str, scope: str = "today", user=Depends(current_user)):
    f = await get_family(fid)
    members = f.get("members", [])
    if scope == "today":
        docs = await db.family_checkins.find({"family_id": fid, "day": ist_day(), "user_id": {"$in": members}}, {"_id": 0}).sort("ts", 1).to_list(1000)
        rows = [{"user_id": d["user_id"], "ts": d["ts"], "value": None} for d in docs]
    else:
        agg = await db.family_checkins.aggregate([{"$match": {"family_id": fid, "user_id": {"$in": members}}},
                                                 {"$group": {"_id": "$user_id", "n": {"$sum": 1}, "first": {"$min": "$ts"}}}, {"$sort": {"n": -1, "first": 1}}]).to_list(1000)
        rows = [{"user_id": a["_id"], "ts": a["first"], "value": a["n"]} for a in agg]
    us = await users_by_ids([r["user_id"] for r in rows])
    return [{"rank": i + 1, "user": public_user(us[r["user_id"]]), "ts": r["ts"], "days": r["value"]} for i, r in enumerate(rows) if r["user_id"] in us]


@api.get("/families/{fid}/rooms")
async def family_rooms(fid: str, user=Depends(current_user)):
    f = await get_family(fid)
    rooms = await db.rooms.find({"owner_id": {"$in": f.get("members", [])}}, {"_id": 0}).sort("heat", -1).limit(30).to_list(30)
    owners = await users_by_ids([r["owner_id"] for r in rooms])
    cutoff = now_ts() - STALE_SECONDS
    counts = {}
    async for p in db.room_presence.find({"room_id": {"$in": [r["room_id"] for r in rooms]}, "last_seen": {"$gt": cutoff}}, {"_id": 0, "room_id": 1}):
        counts[p["room_id"]] = counts.get(p["room_id"], 0) + 1
    top = await top3_today()
    out = [room_card(r, owners, counts.get(r["room_id"], 0)) | {"day_rank": top.get(r["room_id"])} for r in rooms]
    out.sort(key=lambda x: (x["online"], x["heat"]), reverse=True)
    return out


class FamInviteIn(BaseModel):
    user_ids: list = Field(min_length=1, max_length=100)


@api.post("/families/{fid}/invite")
async def family_invite(fid: str, body: FamInviteIn, user=Depends(current_user)):
    f = await get_family(fid)
    if user["user_id"] not in f.get("members", []):
        raise HTTPException(403, "Join this family first")
    valid = await users_by_ids([str(i) for i in body.user_ids])
    sent = 0
    for uid in dict.fromkeys(str(i) for i in body.user_ids):
        if uid not in valid or uid in f["members"] or await db.family_invites.find_one({"family_id": fid, "to_id": uid, "status": "pending"}):
            continue
        await db.family_invites.insert_one({"id": uuid.uuid4().hex, "family_id": fid, "from_id": user["user_id"], "to_id": uid, "status": "pending", "ts": now_ts()})
        await notify_user(uid, "family", f"invited you to join family {f['name']}", user, fid)
        sent += 1
    return {"ok": True, "sent": sent}


@api.get("/family-invites")
async def my_family_invites(user=Depends(current_user)):
    inv = await db.family_invites.find({"to_id": user["user_id"], "status": "pending"}, {"_id": 0}).sort("ts", -1).to_list(50)
    fams = {f["family_id"]: f for f in await db.families.find({"family_id": {"$in": [i["family_id"] for i in inv]}}, {"_id": 0}).to_list(50)}
    us = await users_by_ids([i["from_id"] for i in inv])
    return [{"id": i["id"], "ts": i["ts"], "from": public_user(us.get(i["from_id"])),
             "family": {"family_id": i["family_id"], "name": fams[i["family_id"]]["name"], "avatar": fams[i["family_id"]].get("avatar", ""), "count": len(fams[i["family_id"]].get("members", []))}}
            for i in inv if i["family_id"] in fams]


@api.post("/family-invites/{iid}/{action}")
async def answer_family_invite(iid: str, action: str, user=Depends(current_user)):
    if action not in ("accept", "decline"):
        raise HTTPException(400, "Invalid action")
    inv = await db.family_invites.find_one({"id": iid, "to_id": user["user_id"], "status": "pending"}, {"_id": 0})
    if not inv:
        raise HTTPException(404, "Invite not found")
    if action == "accept" and await db.families.find_one({"members": user["user_id"]}):
        raise HTTPException(400, "You are already in a family")
    await db.family_invites.update_one({"id": iid}, {"$set": {"status": action + "ed"}})
    if action == "accept":
        f = await get_family(inv["family_id"])
        await db.families.update_one({"family_id": f["family_id"]}, {"$addToSet": {"members": user["user_id"]}, "$pull": {"requests": user["user_id"]}})
        await notify_user(inv["from_id"], "family", f"accepted your invite and joined family {f['name']}", user, f["family_id"])
    return {"ok": True, "family_id": inv["family_id"]}



# ---------------- seat invites ----------------
class InviteIn(BaseModel):
    user_id: str
    index: int = Field(ge=1, lt=SEAT_MAX)


@api.post("/rooms/{room_id}/invite")
async def invite_seat(room_id: str, body: InviteIn, user=Depends(current_user)):
    room = await get_room(room_id)
    if not is_room_staff(room, user):
        raise HTTPException(403, "Only room owner/admin can invite")
    if body.index >= len(room["seats"]):
        raise HTTPException(400, "Seat not found")
    if room["seats"][body.index]["user_id"]:
        raise HTTPException(400, "Seat is already taken")
    if room["seats"][body.index]["locked"]:
        raise HTTPException(400, "This seat is locked")
    if body.user_id in room.get("blocked", []):
        raise HTTPException(400, "User is blocked from this room")
    if not await db.room_presence.find_one({"room_id": room_id, "user_id": body.user_id, "allowed": True, "last_seen": {"$gt": now_ts() - STALE_SECONDS}}):
        raise HTTPException(400, "User is not in the room")
    await db.seat_invites.update_many({"room_id": room_id, "user_id": body.user_id, "status": "pending"}, {"$set": {"status": "replaced"}})
    await db.seat_invites.insert_one({"id": uuid.uuid4().hex, "room_id": room_id, "user_id": body.user_id, "seat_index": body.index,
                                      "from": public_user(user), "status": "pending", "ts": now_ts()})
    await notify(room_id)
    return {"ok": True}


@api.post("/rooms/{room_id}/invite/{action}")
async def answer_invite(room_id: str, action: str, user=Depends(current_user)):
    if action not in ("accept", "decline"):
        raise HTTPException(400, "Invalid action")
    room0 = await get_room(room_id)
    if user["user_id"] in room0.get("blocked", []):
        raise HTTPException(403, "You are blocked from this room")
    inv = await db.seat_invites.find_one_and_update({"room_id": room_id, "user_id": user["user_id"], "status": "pending"},
                                                    {"$set": {"status": action}})
    if not inv:
        raise HTTPException(404, "No pending invite")
    if action == "accept":
        room = await get_room(room_id)
        seats = room["seats"]
        idx = inv["seat_index"]
        if seats[idx]["user_id"] or seats[idx]["locked"]:
            free = [s["index"] for s in seats[1:] if not s["user_id"] and not s["locked"]]
            if not free:
                raise HTTPException(400, "No free seat available")
            idx = free[0]
        place_user(seats, idx, user["user_id"])
        await set_seats(room_id, seats)
        await db.seat_requests.update_many({"room_id": room_id, "user_id": user["user_id"], "status": "pending"}, {"$set": {"status": "cancelled"}})
    await notify(room_id)
    return {"ok": True}


# ---------------- Ludo (server-authoritative, up to 4 seated players) ----------------
LUDO_COLORS = ["red", "green", "yellow", "blue"]
LUDO_SAFE = {0, 8, 13, 21, 26, 34, 39, 47}


def ludo_track(pidx: int, rel: int) -> Optional[int]:
    return (13 * pidx + rel) % 52 if 0 <= rel <= 50 else None


def ludo_movable(game: dict, pidx: int, dice: int) -> list:
    toks = game["players"][pidx]["tokens"]
    out = []
    for i, p in enumerate(toks):
        if p == -1 and dice == 6:
            out.append(i)
        elif 0 <= p and p + dice <= 56:
            out.append(i)
    return out


def ludo_next(game: dict):
    n = len(game["players"])
    for k in range(1, n + 1):
        j = (game["turn"] + k) % n
        if game["players"][j]["user_id"] not in game["ranking"]:
            game["turn"] = j
            break
    game["dice"], game["rolled"] = None, False


class LudoMoveIn(BaseModel):
    token: int = Field(ge=0, le=3)


async def save_ludo(room_id: str, game: Optional[dict]):
    await db.rooms.update_one({"room_id": room_id}, {"$set": {"ludo": game}})
    await notify(room_id)
    return game


@api.post("/rooms/{room_id}/ludo/start")
async def ludo_start(room_id: str, user=Depends(current_user)):
    room = await get_room(room_id)
    if not is_room_staff(room, user):
        raise HTTPException(403, "Only room owner/admin can start Ludo")
    ids = [s["user_id"] for s in room["seats"] if s["user_id"]][:4]
    if (room.get("ludo") or {}).get("status") == "playing":
        raise HTTPException(400, "Ludo game already running")
    if len(ids) < 2:
        raise HTTPException(400, "Ludo needs at least 2 users on seats")
    us = await users_by_ids(ids)
    game = {"id": uuid.uuid4().hex, "status": "playing", "turn": 0, "dice": None, "rolled": False, "ranking": [], "last": "Game started",
            "players": [{"user_id": i, "name": us[i]["name"], "picture": us[i].get("picture", ""), "color": LUDO_COLORS[k], "tokens": [-1, -1, -1, -1]}
                        for k, i in enumerate(ids)]}
    await post_msg(room_id, "system", f"Ludo started: {', '.join(p['name'] for p in game['players'])}")
    return await save_ludo(room_id, game)


@api.post("/rooms/{room_id}/ludo/roll")
async def ludo_roll(room_id: str, user=Depends(current_user)):
    room = await get_room(room_id)
    game = room.get("ludo")
    if not game or game["status"] != "playing":
        raise HTTPException(400, "No active game")
    p = game["players"][game["turn"]]
    if p["user_id"] != user["user_id"]:
        raise HTTPException(403, "Not your turn")
    if game["rolled"]:
        raise HTTPException(400, "Already rolled, move a token")
    dice = random.randint(1, 6)
    game.update({"dice": dice, "rolled": True, "last": f"{p['name']} rolled {dice}",
                 "last_roll": {"n": (game.get("last_roll") or {}).get("n", 0) + 1, "value": dice, "by": game["turn"]}})
    if not ludo_movable(game, game["turn"], dice):
        game["last"] += " — no move"
        ludo_next(game)
    return await save_ludo(room_id, game)


@api.post("/rooms/{room_id}/ludo/move")
async def ludo_move(room_id: str, body: LudoMoveIn, user=Depends(current_user)):
    room = await get_room(room_id)
    game = room.get("ludo")
    if not game or game["status"] != "playing":
        raise HTTPException(400, "No active game")
    pidx = game["turn"]
    p = game["players"][pidx]
    if p["user_id"] != user["user_id"] or not game["rolled"]:
        raise HTTPException(403, "Not your move")
    dice = game["dice"]
    if body.token not in ludo_movable(game, pidx, dice):
        raise HTTPException(400, "This token cannot move")
    cur = p["tokens"][body.token]
    new = 0 if cur == -1 else cur + dice
    p["tokens"][body.token] = new
    extra = dice == 6
    game["last"] = f"{p['name']} moved"
    game["last_move"] = {"n": (game.get("last_move") or {}).get("n", 0) + 1, "p": pidx, "token": body.token, "steps": 1 if cur == -1 else dice}
    sq = ludo_track(pidx, new)
    if sq is not None and sq not in LUDO_SAFE:
        for j, op in enumerate(game["players"]):
            if j == pidx:
                continue
            for t, pos in enumerate(op["tokens"]):
                if ludo_track(j, pos) == sq:
                    op["tokens"][t] = -1
                    extra = True
                    game["last"] = f"{p['name']} captured {op['name']}'s gothi!"
    if new == 56:
        extra = True
    if all(t == 56 for t in p["tokens"]) and p["user_id"] not in game["ranking"]:
        game["ranking"].append(p["user_id"])
        game["last"] = f"{p['name']} finished #{len(game['ranking'])}!"
        extra = False
        if len(game["ranking"]) >= len(game["players"]) - 1:
            game["ranking"] += [x["user_id"] for x in game["players"] if x["user_id"] not in game["ranking"]]
            game["status"] = "finished"
            await post_msg(room_id, "system", f"Ludo winner: {game['players'][[x['user_id'] for x in game['players']].index(game['ranking'][0])]['name']}")
            return await save_ludo(room_id, game)
    if extra:
        game["dice"], game["rolled"] = None, False
    else:
        ludo_next(game)
    return await save_ludo(room_id, game)


@api.post("/rooms/{room_id}/ludo/end")
async def ludo_end(room_id: str, user=Depends(current_user)):
    room = await get_room(room_id)
    if not is_room_staff(room, user):
        raise HTTPException(403, "Only room owner/admin can close Ludo")
    return await save_ludo(room_id, None) or {"ok": True}


# ---------------- 1:1 voice call signaling ----------------
USER_SOCKETS: Dict[str, WebSocket] = {}


@app.websocket("/api/ws/user")
async def user_ws(websocket: WebSocket):
    uid = await resolve_user_id(websocket.cookies, websocket.headers)
    await websocket.accept()
    if not uid:
        await websocket.close(code=4401)
        return
    me = await db.users.find_one({"user_id": uid}, {"_id": 0, "password_hash": 0})
    USER_SOCKETS[uid] = websocket
    try:
        while True:
            msg = await websocket.receive_json()
            to = msg.get("to")
            if msg.get("type") == "call" and to and (msg.get("data") or {}).get("kind") == "ring":
                st = await chat_settings(to, uid)
                if st["blocked"] or st["block_calls"] or not privacy_of(await db.users.find_one({"user_id": to}, {"_id": 0, "privacy": 1}))["accept_calls"]:
                    await ws_send(websocket, {"type": "call", "from": to, "data": {"kind": "offline"}})
                    continue
            if msg.get("type") == "call" and to:
                target = USER_SOCKETS.get(to)
                if target:
                    await ws_send(target, {"type": "call", "from": uid, "from_user": public_user(me), "data": msg.get("data")})
                elif (msg.get("data") or {}).get("kind") == "ring":
                    await ws_send(websocket, {"type": "call", "from": to, "data": {"kind": "offline"}})
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        if USER_SOCKETS.get(uid) is websocket:
            del USER_SOCKETS[uid]



# ---------------- WebSocket signaling (free WebRTC) ----------------
ROOM_SOCKETS: Dict[str, Dict[str, WebSocket]] = {}


async def ws_send(ws: WebSocket, data: dict):
    try:
        await asyncio.wait_for(ws.send_json(data), timeout=3)
    except Exception:
        pass


NOTIFY_PENDING: set = set()


async def _notify_flush(room_id: str):
    await asyncio.sleep(0.25)
    NOTIFY_PENDING.discard(room_id)
    socks = list(ROOM_SOCKETS.get(room_id, {}).values())
    for i in range(0, len(socks), 200):
        await asyncio.gather(*(ws_send(ws, {"type": "refresh"}) for ws in socks[i:i + 200]))


async def notify(room_id: str):
    if room_id in NOTIFY_PENDING:
        return
    NOTIFY_PENDING.add(room_id)
    asyncio.create_task(_notify_flush(room_id))


@app.websocket("/api/ws/rooms/{room_id}")
async def room_ws(websocket: WebSocket, room_id: str):
    uid = await resolve_user_id(websocket.cookies, websocket.headers)
    if not uid:
        tok = websocket.query_params.get("token")
        uid = jwt_user_id(tok) or await session_user_id(tok)
    p = await db.room_presence.find_one({"room_id": room_id, "user_id": uid}, {"_id": 0}) if uid else None
    if not uid or not p or not p.get("allowed"):
        await websocket.accept()
        await websocket.close(code=4401)
        return
    await websocket.accept()
    peers = ROOM_SOCKETS.setdefault(room_id, {})
    old = peers.get(uid)
    if old:
        await old.close(code=4000)
    peers[uid] = websocket
    await ws_send(websocket, {"type": "peers", "peers": [k for k in peers if k != uid], "you": uid})
    for k, w in list(peers.items()):
        if k != uid:
            await ws_send(w, {"type": "peer-joined", "peer": uid})
    try:
        while True:
            msg = await websocket.receive_json()
            if msg.get("type") == "signal" and msg.get("to") in peers:
                await ws_send(peers[msg["to"]], {"type": "signal", "from": uid, "data": msg.get("data")})
            elif msg.get("type") == "ping":
                await db.room_presence.update_one({"room_id": room_id, "user_id": uid}, {"$set": {"last_seen": now_ts()}})
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        if ROOM_SOCKETS.get(room_id, {}).get(uid) is websocket:
            del ROOM_SOCKETS[room_id][uid]
            for w in list(ROOM_SOCKETS[room_id].values()):
                await ws_send(w, {"type": "peer-left", "peer": uid})


class SeatCountIn(BaseModel):
    count: int


@api.post("/rooms/{room_id}/seat-count")
async def set_seat_count(room_id: str, body: SeatCountIn, user=Depends(current_user)):
    room = await db.rooms.find_one({"room_id": room_id}, {"_id": 0})
    if not room or not is_room_staff(room, user):
        raise HTTPException(403, "Only room owner or admins can change seats")
    if body.count not in (8, 12, 16):
        raise HTTPException(400, "Choose 8, 12 or 16 seats")
    lv = user.get("vip_level", 0) if vip_alive(user) else 0
    need = {12: 3, 16: 4}.get(body.count, 0)
    if user.get("role") != "owner" and lv < need:
        raise HTTPException(403, f"{body.count} seats need VIP {need} or higher")
    seats, n = room["seats"], body.count + 1
    if n < len(seats) and any(x["user_id"] for x in seats[n:]):
        raise HTTPException(400, "Some of those seats are taken. Ask them to leave first")
    seats = (seats + [{"index": i, "user_id": None, "mic": False, "locked": False} for i in range(len(seats), n)])[:n]
    await db.rooms.update_one({"room_id": room_id}, {"$set": {"seats": seats}})
    await notify(room_id)
    return {"ok": True, "count": body.count}


def period_start(period: str) -> float:
    now = datetime.now(IST)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "weekly":
        start -= timedelta(days=now.weekday())
    elif period == "monthly":
        start = start.replace(day=1)
    elif period == "all":
        return 0
    return start.timestamp()


@api.get("/rooms/{room_id}/ranking")
async def room_ranking(room_id: str, kind: str = "spender", period: str = "today", user=Depends(current_user)):
    if kind not in ("spender", "receiver") or period not in ("today", "weekly", "monthly", "all"):
        raise HTTPException(400, "Invalid ranking")
    key = "$from_id" if kind == "spender" else "$to_id"
    rows = await db.gift_logs.aggregate([{"$match": {"room_id": room_id, "ts": {"$gte": period_start(period)}}}, {"$group": {"_id": key, "value": {"$sum": "$total"}}},
                                         {"$sort": {"value": -1}}, {"$limit": 50}]).to_list(50)
    us = await users_by_ids([r["_id"] for r in rows])
    return [{"user": public_user(us[r["_id"]]), "value": r["value"]} for r in rows if r["_id"] in us]


@api.get("/rooms/{room_id}/rank-today")
async def room_rank_today(room_id: str, user=Depends(current_user)):
    rows = await db.gift_logs.aggregate([{"$match": {"ts": {"$gte": period_start("today")}, "room_id": {"$ne": None}}}, {"$group": {"_id": "$room_id", "value": {"$sum": "$total"}}},
                                         {"$sort": {"value": -1}}]).to_list(5000)
    idx = next((i for i, r in enumerate(rows) if r["_id"] == room_id), None)
    return {"rank": idx + 1 if idx is not None else None, "value": rows[idx]["value"] if idx is not None else 0, "total_rooms": len(rows)}


@api.get("/users/{user_id}/gifters")
async def user_gifters(user_id: str, user=Depends(current_user)):
    rows = await db.gift_logs.aggregate([{"$match": {"to_id": user_id}}, {"$group": {"_id": "$from_id", "value": {"$sum": "$total"}}}, {"$sort": {"value": -1}}, {"$limit": 50}]).to_list(50)
    us = await users_by_ids([r["_id"] for r in rows])
    return [{"user": public_user(us[r["_id"]]), "value": r["value"]} for r in rows if r["_id"] in us]


# ---------------- treasure box (room gifting milestones) ----------------
TREASURE_FIRST, TREASURE_STEP, TREASURE_PRIZE, TREASURE_SLOTS, TREASURE_SECS = 3_000_000, 7_000_000, 1_000_000, 40, 60


def treasure_target(opened: int) -> int:
    return TREASURE_FIRST + TREASURE_STEP * opened


def treasure_shares() -> list:
    w = [random.random() ** 2 + 0.05 for _ in range(TREASURE_SLOTS)]
    tot = sum(w)
    shares = [max(1, int(TREASURE_PRIZE * x / tot)) for x in w]
    shares[0] += TREASURE_PRIZE - sum(shares)
    random.shuffle(shares)
    return shares


async def treasure_add(room_id: str, total: int):
    room = await db.rooms.find_one_and_update({"room_id": room_id}, {"$inc": {"treasure_gift": total}}, return_document=True,
                                              projection={"_id": 0, "room_id": 1, "name": 1, "cover": 1, "treasure_gift": 1, "treasure_opened": 1})
    if not room:
        return
    opened = room.get("treasure_opened", 0)
    if room.get("treasure_gift", 0) < treasure_target(opened):
        return
    if await db.treasure_boxes.find_one({"room_id": room_id, "ends_at": {"$gt": now_ts()}}, {"_id": 1}):
        return
    res = await db.rooms.update_one({"room_id": room_id, "treasure_opened": {"$in": [opened, None]} if opened == 0 else opened}, {"$set": {"treasure_opened": opened + 1}})
    if not res.modified_count:
        return
    t = now_ts()
    box = {"box_id": uuid.uuid4().hex[:12], "room_id": room_id, "room_name": room.get("name", ""), "number": opened + 1, "created_at": t, "opens_at": t + TREASURE_SECS, "ends_at": t + TREASURE_SECS * 2,
           "prize": TREASURE_PRIZE, "slots": TREASURE_SLOTS, "shares": treasure_shares(), "count": 0, "looter_ids": [], "looters": []}
    await db.treasure_boxes.insert_one(box)
    pub = treasure_public(box, None)
    for ws in list(ROOM_SOCKETS.get(room_id, {}).values()):
        await ws_send(ws, {"type": "treasure_open", "box": pub})
    banner = {"type": "treasure_banner", "room_id": room_id, "room_name": box["room_name"], "cover": room.get("cover", ""), "ends_at": box["ends_at"]}
    for rid, peers in list(ROOM_SOCKETS.items()):
        if rid != room_id and not rid.startswith("sheep_"):
            for ws in list(peers.values()):
                await ws_send(ws, banner)


def treasure_public(box: dict, uid: Optional[str]) -> dict:
    mine = next((x["amount"] for x in box.get("looters", []) if x["user_id"] == uid), None) if uid else None
    top = sorted(box.get("looters", []), key=lambda x: -x["amount"])
    return {"box_id": box["box_id"], "room_id": box["room_id"], "room_name": box["room_name"], "number": box["number"], "opens_at": box["opens_at"], "ends_at": box["ends_at"], "prize": box["prize"],
            "slots": box["slots"], "left": box["slots"] - box["count"], "mine": mine, "looted": uid in box.get("looter_ids", []) if uid else False, "top": top[:40]}


@api.get("/rooms/{room_id}/treasure")
async def treasure_status(room_id: str, user=Depends(current_user)):
    room = await db.rooms.find_one({"room_id": room_id}, {"_id": 0, "room_id": 1, "treasure_gift": 1, "treasure_opened": 1})
    if room is None:
        raise HTTPException(404, "Room not found")
    opened = room.get("treasure_opened", 0)
    progress, target = room.get("treasure_gift", 0), treasure_target(opened)
    prev = treasure_target(opened - 1) if opened else 0
    box = await db.treasure_boxes.find_one({"room_id": room_id}, {"_id": 0}, sort=[("opens_at", -1)])
    active = box if box and box["ends_at"] > now_ts() else None
    return {"progress": progress, "target": target, "prev": prev, "next_in": max(0, target - progress), "opened": opened,
            "active": treasure_public(active, user["user_id"]) if active else None,
            "last": treasure_public(box, user["user_id"]) if box and not active else None}


@api.post("/rooms/{room_id}/treasure/{box_id}/loot")
async def treasure_loot(room_id: str, box_id: str, user=Depends(current_user)):
    uid = user["user_id"]
    if not await db.room_presence.find_one({"room_id": room_id, "user_id": uid, "allowed": True}, {"_id": 1}):
        raise HTTPException(403, "Join the room to loot the treasure box")
    box = await db.treasure_boxes.find_one_and_update(
        {"box_id": box_id, "room_id": room_id, "opens_at": {"$lte": now_ts()}, "ends_at": {"$gt": now_ts()}, "count": {"$lt": TREASURE_SLOTS}, "looter_ids": {"$ne": uid}},
        {"$inc": {"count": 1}, "$push": {"looter_ids": uid}}, return_document=True, projection={"_id": 0})
    if not box:
        b = await db.treasure_boxes.find_one({"box_id": box_id}, {"_id": 0})
        if not b:
            raise HTTPException(404, "Treasure box not found")
        if uid in b.get("looter_ids", []):
            raise HTTPException(400, "You already looted this box")
        if b["ends_at"] <= now_ts():
            raise HTTPException(400, "Treasure box closed")
        if b.get("opens_at", 0) > now_ts():
            raise HTTPException(400, f"Box opens in {int(b['opens_at'] - now_ts()) + 1}s")
        raise HTTPException(400, "All 40 loots are taken!")
    amount = box["shares"][box["count"] - 1]
    pu = public_user(user)
    await db.treasure_boxes.update_one({"box_id": box_id}, {"$push": {"looters": {"user_id": uid, "user": pu, "amount": amount, "ts": now_ts()}}})
    await db.users.update_one({"user_id": uid}, {"$inc": {"coins": amount}})
    await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": uid, "kind": "treasure", "coins": amount, "diamonds": 0, "note": f"Treasure Box · {box['room_name']}", "ts": now_ts()})
    for ws in list(ROOM_SOCKETS.get(room_id, {}).values()):
        await ws_send(ws, {"type": "treasure_loot", "box_id": box_id, "left": TREASURE_SLOTS - box["count"], "user": pu, "amount": amount})
    me = await db.users.find_one({"user_id": uid}, {"_id": 0, "coins": 1})
    return {"amount": amount, "coins": me.get("coins", 0), "left": TREASURE_SLOTS - box["count"]}


# ---------------- color card game (shared rounds) ----------------
GAME_CARDS = [("black", "Black", 5), ("pink", "Pink", 5), ("blue", "Blue", 5), ("white", "White", 10),
              ("red", "Red", 10), ("purple", "Purple", 15), ("orange", "Orange", 25), ("green", "Green", 45)]
GAME_MULT = {c: m for c, _, m in GAME_CARDS}
GAME_BET_TIME, GAME_REVEAL_TIME = 30, 8
GAME_ROUND = GAME_BET_TIME + GAME_REVEAL_TIME
GAME_AMOUNTS = (50, 100, 500, 1000, 2000, 5000, 10000, 20000, 200000, 500000)
GAME_MAX_CARDS = 4
GAME_RETURN = 0.95
GAME_WIN_CAP = 0.85


class GameBetIn(BaseModel):
    cards: list[str] = Field(min_length=1, max_length=GAME_MAX_CARDS)
    amount: int


GAME_WEIGHT = {"black": 25, "pink": 25, "blue": 25, "white": 9, "red": 9, "purple": 5, "orange": 2.1, "green": 1.3}
GAME_HOURLY_CAP = {"orange": 2, "green": 2}
GAME_BIG_MULT = 45
GAME_BIG_AMOUNT = 10000
GAME_BIG_WIN: dict = {}


def pick_card(payout: dict, pool: int, blocked: set = frozenset()) -> str:
    # players win often (cheap cards favoured) while the expected payout stays <= GAME_RETURN of the pool
    allowed = [c for c in GAME_MULT if c not in blocked]
    bet = [c for c in allowed if payout.get(c)]
    free = [c for c in allowed if not payout.get(c)]
    if not bet:
        return random.choices(free, weights=[GAME_WEIGHT[c] for c in free])[0]
    if not free:
        safe = [c for c in bet if payout[c] <= GAME_RETURN * pool]
        if not safe:
            return min(bet, key=lambda c: payout[c])
        return random.choices(safe, weights=[GAME_WEIGHT[c] for c in safe])[0]
    w = [GAME_WEIGHT[c] for c in bet]
    exp_win = sum(wi * payout[c] for wi, c in zip(w, bet)) / sum(w)
    p_win = min(GAME_WIN_CAP, GAME_RETURN * pool / exp_win)
    if random.random() < p_win:
        return random.choices(bet, weights=w)[0]
    return random.choices(free, weights=[GAME_WEIGHT[c] for c in free])[0]


async def game_blocked_cards(round_no: int) -> set:
    since = round_no - int(3600 // GAME_ROUND)
    blocked = set()
    for c, cap in GAME_HOURLY_CAP.items():
        if await db.game_rounds.count_documents({"status": "settled", "card": c, "round_no": {"$gte": since}}) >= cap:
            blocked.add(c)
    return blocked


async def game_settle(round_no: int):
    try:
        await db.game_rounds.insert_one({"round_no": round_no, "status": "settling", "ts": now_ts()})
    except DuplicateKeyError:
        return
    bets = await db.game_bets.find({"round_no": round_no}, {"_id": 0}).to_list(20000)
    pool = sum(b["amount"] for b in bets)
    payout = {}
    for b in bets:
        payout[b["card"]] = payout.get(b["card"], 0) + b["amount"] * GAME_MULT[b["card"]]
    card = pick_card(payout, pool, await game_blocked_cards(round_no))
    wins = {}
    for b in bets:
        if b["card"] == card:
            wins[b["user_id"]] = wins.get(b["user_id"], 0) + b["amount"] * GAME_MULT[card]
    for uid, amt in wins.items():
        await db.users.update_one({"user_id": uid}, {"$inc": {"coins": amt, "game_won": amt}})
    winners = sorted(({"user_id": u, "amount": a} for u, a in wins.items()), key=lambda x: -x["amount"])
    await db.game_rounds.update_one({"round_no": round_no}, {"$set": {"status": "settled", "card": card, "pool": pool, "winners": winners[:20]}})
    if winners and (GAME_MULT[card] >= GAME_BIG_MULT or winners[0]["amount"] >= GAME_BIG_AMOUNT):
        top = await db.users.find_one({"user_id": winners[0]["user_id"]}, {"_id": 0})
        GAME_BIG_WIN.update({"id": round_no, "user": public_user(top), "amount": winners[0]["amount"], "mult": GAME_MULT[card],
                             "card": card, "count": len(winners), "ts": now_ts()})


@api.get("/game/state")
async def game_state(user=Depends(current_user)):
    t = now_ts()
    rn = int(t // GAME_ROUND)
    left = rn * GAME_ROUND + GAME_BET_TIME - t
    phase = "betting" if left > 0 else "reveal"
    if phase == "reveal":
        await game_settle(rn)
    done = set(await db.game_rounds.distinct("round_no", {"round_no": {"$gte": rn - 200}}))
    for old in await db.game_bets.distinct("round_no", {"round_no": {"$gte": rn - 200, "$lt": rn}}):
        if old not in done:
            await game_settle(old)
    await db.game_presence.update_one({"user_id": user["user_id"]}, {"$set": {"ts": t}}, upsert=True)
    online = await db.game_presence.count_documents({"ts": {"$gt": t - 20}})
    cur = await db.game_rounds.find_one({"round_no": rn, "status": "settled"}, {"_id": 0}) if phase == "reveal" else None
    recent = await db.game_rounds.find({"status": "settled", "round_no": {"$lt": rn}}, {"_id": 0}).sort("round_no", -1).limit(12).to_list(12)
    mine = await db.game_bets.find({"round_no": rn, "user_id": user["user_id"]}, {"_id": 0}).to_list(50)
    my_bets = {}
    for b in mine:
        my_bets[b["card"]] = my_bets.get(b["card"], 0) + b["amount"]
    last_win = [w for r in ([cur] if cur else []) for w in r.get("winners", [])]
    pool = await db.game_rounds.find({"status": "settled", "round_no": {"$lt": rn}, "ts": {"$gte": period_start("today")}}, {"_id": 0, "winners": 1}).sort("round_no", -1).limit(40).to_list(40)
    best = {}
    for w in (w for r in pool for w in r.get("winners", [])):
        if w["amount"] > best.get(w["user_id"], 0):
            best[w["user_id"]] = w["amount"]
    top = sorted(({"user_id": u, "amount": a} for u, a in best.items()), key=lambda x: -x["amount"])[:25]
    totals = {}
    for row in await db.game_bets.aggregate([{"$match": {"round_no": rn}}, {"$group": {"_id": "$card", "coins": {"$sum": "$amount"}, "users": {"$addToSet": "$user_id"}}}]).to_list(20):
        totals[row["_id"]] = {"coins": row["coins"], "players": len(row["users"])}
    prev_rn = await db.game_bets.find_one({"user_id": user["user_id"], "round_no": {"$lt": rn}}, {"_id": 0, "round_no": 1}, sort=[("round_no", -1)])
    last_bets = {}
    if prev_rn:
        for b in await db.game_bets.find({"user_id": user["user_id"], "round_no": prev_rn["round_no"]}, {"_id": 0}).to_list(50):
            last_bets[b["card"]] = last_bets.get(b["card"], 0) + b["amount"]
    m = await users_by_ids([w["user_id"] for w in top + last_win])
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "coins": 1, "role": 1, "game_won": 1})
    return {"round_no": rn, "phase": phase, "ends_in": max(0, left) if phase == "betting" else GAME_ROUND - (t - rn * GAME_ROUND),
            "cards": [{"id": c, "name": n, "mult": x} for c, n, x in GAME_CARDS], "amounts": GAME_AMOUNTS, "max_cards": GAME_MAX_CARDS,
            "my_bets": my_bets, "result": cur.get("card") if cur else None,
            "my_win": next((w["amount"] for w in last_win if w["user_id"] == user["user_id"]), 0),
            "history": [r["card"] for r in recent],
            "winners": [{"user": public_user(m.get(w["user_id"])), "amount": w["amount"]} for w in top if m.get(w["user_id"])],
            "card_totals": totals, "last_bets": last_bets, "repeated": any(b.get("repeat") for b in mine),
            "online": online, "coins": me.get("coins", 0), "unlimited": me.get("role") == "owner", "win_balance": me.get("game_won", 0)}


@api.post("/game/bet")
async def game_bet(body: GameBetIn, user=Depends(current_user)):
    t = now_ts()
    rn = int(t // GAME_ROUND)
    if rn * GAME_ROUND + GAME_BET_TIME - t <= 0:
        raise HTTPException(400, "Betting closed, wait for the next round")
    cards = list(dict.fromkeys(body.cards))
    if body.amount not in GAME_AMOUNTS or any(c not in GAME_MULT for c in cards):
        raise HTTPException(400, "Invalid bet")
    have = await db.game_bets.distinct("card", {"round_no": rn, "user_id": user["user_id"]})
    if len(set(have) | set(cards)) > GAME_MAX_CARDS:
        raise HTTPException(400, f"You can bet on max {GAME_MAX_CARDS} cards per round")
    total = body.amount * len(cards)
    if user["role"] != "owner":
        if not await db.users.find_one_and_update({"user_id": user["user_id"], "coins": {"$gte": total}}, {"$inc": {"coins": -total}}):
            raise HTTPException(400, "Not enough coins")
    await db.game_bets.insert_many([{"round_no": rn, "user_id": user["user_id"], "card": c, "amount": body.amount, "ts": t} for c in cards])
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "coins": 1})
    return {"ok": True, "coins": me.get("coins", 0)}


@api.post("/game/repeat")
async def game_repeat(user=Depends(current_user)):
    t = now_ts()
    rn = int(t // GAME_ROUND)
    if rn * GAME_ROUND + GAME_BET_TIME - t <= 0:
        raise HTTPException(400, "Betting closed, wait for the next round")
    prev_rn = await db.game_bets.find_one({"user_id": user["user_id"], "round_no": {"$lt": rn}}, {"_id": 0, "round_no": 1}, sort=[("round_no", -1)])
    if not prev_rn:
        raise HTTPException(400, "No previous bet to repeat")
    rows = await db.game_bets.find({"user_id": user["user_id"], "round_no": prev_rn["round_no"]}, {"_id": 0}).to_list(50)
    if await db.game_bets.find_one({"round_no": rn, "user_id": user["user_id"], "repeat": True}):
        raise HTTPException(400, "Repeat already used this round")
    have = await db.game_bets.distinct("card", {"round_no": rn, "user_id": user["user_id"]})
    if len(set(have) | {r["card"] for r in rows}) > GAME_MAX_CARDS:
        raise HTTPException(400, f"You can bet on max {GAME_MAX_CARDS} cards per round")
    total = sum(r["amount"] for r in rows)
    if user["role"] != "owner":
        if not await db.users.find_one_and_update({"user_id": user["user_id"], "coins": {"$gte": total}}, {"$inc": {"coins": -total}}):
            raise HTTPException(400, "Not enough coins")
    await db.game_bets.insert_many([{"round_no": rn, "user_id": user["user_id"], "card": r["card"], "amount": r["amount"], "ts": t, "repeat": True} for r in rows])
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "coins": 1})
    return {"ok": True, "coins": me.get("coins", 0), "total": total}




# ---------------- device tracking + referral panel ----------------
TEMP_EMAIL_DOMAINS = {"mailinator.com", "tempmail.com", "temp-mail.org", "10minutemail.com", "guerrillamail.com", "guerrillamail.net", "sharklasers.com",
                      "yopmail.com", "trashmail.com", "getnada.com", "dispostable.com", "maildrop.cc", "fakeinbox.com", "throwawaymail.com", "mohmal.com",
                      "emailondeck.com", "tempail.com", "mintemail.com", "mytemp.email", "tempmailo.com", "temp-mail.io", "minuteinbox.com", "moakt.com",
                      "1secmail.com", "1secmail.net", "1secmail.org", "emailnator.com", "burnermail.io", "spamgourmet.com", "mailnesia.com", "inboxkitten.com",
                      "tmail.ws", "tmpmail.org", "tmpmail.net", "fakemail.net", "luxusmail.org", "cuvox.de", "dayrep.com", "teleworm.us", "armyspy.com",
                      "rhyta.com", "jourrapide.com", "superrito.com", "einrot.com", "gustr.com", "fleckens.hu", "tempinbox.com", "mailcatch.com",
                      "spambox.us", "trbvm.com", "kzccv.com", "wuuvo.com", "vvatxiy.com", "ezztt.com", "txcct.com", "dropmail.me", "10mail.org", "emltmp.com",
                      "zeroe.ml", "laafd.com", "cyclelove.cc", "bltiwd.com", "rteet.com", "tempr.email", "discard.email", "mailpoof.com", "harakirimail.com"}
REF_DEFAULT = {"old_coins": 3_000_000, "new_coins": 3_000_000, "phone_prefixes": [], "extra_domains": [], "new_days": 7}


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return (fwd.split(",")[0].strip() if fwd else "") or (request.client.host if request.client else "")


class DeviceIn(BaseModel):
    device_id: str = Field(min_length=8, max_length=80)
    fp: str = Field(min_length=8, max_length=80)


@api.post("/device/ping")
async def device_ping(body: DeviceIn, request: Request, user=Depends(current_user)):
    ip = client_ip(request)
    t = now_ts()
    await db.devices.update_one({"device_id": body.device_id, "user_id": user["user_id"]},
                                {"$set": {"fp": body.fp, "ip": ip, "last_seen": t}, "$setOnInsert": {"first_seen": t}}, upsert=True)
    if not user.get("signup_device"):
        await db.users.update_one({"user_id": user["user_id"], "signup_device": {"$exists": False}},
                                  {"$set": {"signup_device": body.device_id, "signup_fp": body.fp, "signup_ip": ip}})
    return {"ok": True}


async def ref_cfg() -> dict:
    d = await db.app_settings.find_one({"key": "referral"}, {"_id": 0}) or {}
    return {**REF_DEFAULT, **{k: v for k, v in d.items() if k in REF_DEFAULT}}


def created_ts(u: dict) -> float:
    try:
        return datetime.fromisoformat(u.get("created_at")).timestamp()
    except Exception:
        return 0.0


def ip_prefix(ip: str) -> str:
    return ".".join(ip.split(".")[:3]) if "." in ip else ip[:19]


async def referral_check(old: Optional[dict], new: Optional[dict], cfg: dict) -> Optional[str]:
    if not old or not new:
        return "User ID not found"
    if old["user_id"] == new["user_id"]:
        return "Old and new ID are the same"
    if old.get("banned") or new.get("banned"):
        return "Illegal: banned ID"
    if await db.referrals.find_one({"new_id": new["user_id"], "status": "ok"}):
        return "New user already rewarded"
    nt = created_ts(new)
    if not nt or now_ts() - nt > cfg["new_days"] * 86400:
        return f"Not a new user (older than {cfg['new_days']} days)"
    if created_ts(old) >= nt:
        return "Old user must be older than new user"
    domain = (new.get("email") or "").split("@")[-1].lower()
    if domain in TEMP_EMAIL_DOMAINS or domain in {d.lower().strip() for d in cfg["extra_domains"]}:
        return "Illegal: temp Gmail / email"
    phone = new.get("phone") or ""
    if phone and any(phone.startswith(p.strip()) for p in cfg["phone_prefixes"] if p.strip()):
        return "Illegal: temp number"
    devs = await db.devices.find({"user_id": new["user_id"]}, {"_id": 0}).to_list(50)
    if not devs:
        return "Illegal: device not verified (new user must open the app once)"
    ids = {d["device_id"] for d in devs}
    if await db.devices.find_one({"device_id": {"$in": list(ids)}, "user_id": {"$ne": new["user_id"]}}):
        return "Illegal: another ID on the same phone"
    for d in devs:
        win = d.get("first_seen", now_ts())
        others = await db.devices.find({"fp": d["fp"], "user_id": {"$ne": new["user_id"]}, "last_seen": {"$gt": win - 2 * 86400}}, {"_id": 0, "ip": 1}).to_list(200)
        if any(o.get("ip") and o.get("ip") == d.get("ip") for o in others):
            return "Illegal: clone app / same phone"
    fps = list({d["fp"] for d in devs})
    if await db.referrals.find_one({"status": "ok", "new_fps": {"$in": fps}, "new_id": {"$ne": new["user_id"]}}) or \
            await db.referrals.find_one({"status": "ok", "new_devices": {"$in": list(ids)}, "new_id": {"$ne": new["user_id"]}}):
        return "Illegal: this phone already got a new-user reward"
    old_ids = {d["device_id"] async for d in db.devices.find({"user_id": old["user_id"]}, {"_id": 0, "device_id": 1})}
    if old_ids & ids:
        return "Illegal: old and new ID on the same phone"
    return None


def require_ref_admin(user: dict):
    if not (is_developer(user) or user.get("role") == "owner"):
        raise HTTPException(403, "Only owner or developer can do this")


async def require_referral(user: dict):
    if not (user.get("referral_access") or is_developer(user) or user.get("role") == "owner"):
        raise HTTPException(403, "You don't have the Referral panel")


@api.get("/dev/referral")
async def dev_referral(user=Depends(current_user)):
    require_ref_admin(user)
    agents = await db.users.find({"referral_access": True}, {"_id": 0, "password_hash": 0}).to_list(200)
    return {"config": await ref_cfg(), "agents": [public_user(a) for a in agents]}


class RefCfgIn(BaseModel):
    old_coins: int = Field(ge=0, le=100_000_000)
    new_coins: int = Field(ge=0, le=100_000_000)
    phone_prefixes: List[str] = []
    extra_domains: List[str] = []


@api.put("/dev/referral")
async def dev_referral_save(body: RefCfgIn, user=Depends(current_user)):
    require_ref_admin(user)
    data = {**body.model_dump(), "phone_prefixes": [p.strip() for p in body.phone_prefixes if p.strip()][:200],
            "extra_domains": [d.strip().lower() for d in body.extra_domains if d.strip()][:500]}
    await db.app_settings.update_one({"key": "referral"}, {"$set": data}, upsert=True)
    return await ref_cfg()


@api.post("/dev/referral/access/{uid}")
async def dev_referral_access(uid: str, body: FlagIn, user=Depends(current_user)):
    require_ref_admin(user)
    t = await db.users.find_one({"user_id": uid}, {"_id": 0})
    if not t:
        raise HTTPException(404, "User not found")
    await db.users.update_one({"user_id": uid}, {"$set": {"referral_access": body.value}})
    if body.value:
        await notify_user(uid, "system", "You got the Referral panel. Open it from the Me page", user)
    return {"ok": True, "referral_access": body.value}


class RefPair(BaseModel):
    old_id: str = Field(max_length=20)
    new_id: str = Field(max_length=20)


class RefSendIn(BaseModel):
    pairs: List[RefPair] = Field(min_length=1, max_length=20)


@api.get("/referral")
async def referral_info(user=Depends(current_user)):
    await require_referral(user)
    cfg = await ref_cfg()
    hist = await db.referrals.find({"agent_id": user["user_id"]}, {"_id": 0}).sort("ts", -1).limit(100).to_list(100)
    return {"old_coins": cfg["old_coins"], "new_coins": cfg["new_coins"], "new_days": cfg["new_days"], "history": hist}


@api.post("/referral/send")
async def referral_send(body: RefSendIn, user=Depends(current_user)):
    await require_referral(user)
    cfg = await ref_cfg()
    out, seen = [], set()
    for pr in body.pairs:
        o_id, n_id = pr.old_id.strip(), pr.new_id.strip()
        if not o_id and not n_id:
            continue
        old = await db.users.find_one({"display_id": o_id}, {"_id": 0, "password_hash": 0}) if o_id else None
        new = await db.users.find_one({"display_id": n_id}, {"_id": 0, "password_hash": 0}) if n_id else None
        reason = "New ID used twice in this list" if n_id in seen else await referral_check(old, new, cfg)
        seen.add(n_id)
        row = {"id": uuid.uuid4().hex, "agent_id": user["user_id"], "old_display": o_id, "new_display": n_id,
               "old_id": (old or {}).get("user_id"), "new_id": (new or {}).get("user_id"), "ts": now_ts(),
               "status": "illegal" if reason else "ok", "reason": reason or "", "old_coins": 0 if reason else cfg["old_coins"], "new_coins": 0 if reason else cfg["new_coins"]}
        if not reason:
            nd = await db.devices.find({"user_id": new["user_id"]}, {"_id": 0, "device_id": 1, "fp": 1}).to_list(50)
            row.update({"new_devices": [d["device_id"] for d in nd], "new_fps": [d["fp"] for d in nd]})
            try:
                await db.referrals.insert_one({**row})
            except Exception:
                row.update({"status": "illegal", "reason": "New user already rewarded", "old_coins": 0, "new_coins": 0})
                out.append(row)
                continue
            for uid, amt, other in ((old["user_id"], cfg["old_coins"], new), (new["user_id"], cfg["new_coins"], old)):
                await db.users.update_one({"user_id": uid}, {"$inc": {"coins": amt}})
                await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": uid, "kind": "referral", "coins": amt, "diamonds": 0,
                                                 "note": f"Referral reward with ID {other.get('display_id')}", "ts": now_ts()})
                msg = f"Referral reward: you received {amt:,} coins (with ID {other.get('display_id')})."
                await notify_user(uid, "wallet", msg)
        else:
            await db.referrals.insert_one({**row})
        row.pop("_id", None)
        out.append(row)
    return {"results": out, "sent": sum(1 for r in out if r["status"] == "ok")}



# ---------------- referral invite event (10th -> 10th next month) ----------------
REF_EVENT_COINS = 3_000_000
REF_EVENT_PRIZES = [20_000_000, 15_000_000, 10_000_000]


def ref_event_period(ts: Optional[float] = None) -> tuple:
    d = datetime.fromtimestamp(ts or now_ts(), timezone.utc)
    y, m = (d.year, d.month) if d.day >= 10 else ((d.year, d.month - 1) if d.month > 1 else (d.year - 1, 12))
    start = datetime(y, m, 10, tzinfo=timezone.utc)
    end = datetime(y + (m == 12), 1 if m == 12 else m + 1, 10, tzinfo=timezone.utc)
    return f"{y}-{m:02d}", start.timestamp(), end.timestamp()


async def ref_event_board(key: str, limit: int = 20) -> list:
    _, start, end = ref_event_period(datetime(int(key[:4]), int(key[5:]), 15, tzinfo=timezone.utc).timestamp())
    rows = await db.referrals.aggregate([{"$match": {"status": "ok", "ts": {"$gte": start, "$lt": end}}},
                                         {"$group": {"_id": "$old_id", "n": {"$sum": 1}, "last": {"$max": "$ts"}}},
                                         {"$sort": {"n": -1, "last": 1}}, {"$limit": limit}]).to_list(limit)
    us = await users_by_ids([r["_id"] for r in rows])
    return [{"rank": i + 1, "user": public_user(us.get(r["_id"])), "invites": r["n"]} for i, r in enumerate(rows) if us.get(r["_id"])]


async def ref_event_payout():
    key, start, _ = ref_event_period()
    prev_key, _, prev_end = ref_event_period(start - 3600)
    if now_ts() < prev_end:
        return
    try:
        await db.event_payouts.insert_one({"key": f"ref-{prev_key}", "ts": now_ts()})
    except Exception:
        return
    for row, prize in zip(await ref_event_board(prev_key, 3), REF_EVENT_PRIZES):
        uid = row["user"]["user_id"]
        await db.users.update_one({"user_id": uid}, {"$inc": {"coins": prize}})
        await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": uid, "kind": "event", "coins": prize, "diamonds": 0,
                                         "note": f"Invite event rank #{row['rank']} reward", "ts": now_ts()})
        msg = f"Congratulations! You are #{row['rank']} in the Invite & Earn event and won {prize:,} coins."
        await notify_user(uid, "wallet", msg)


@api.get("/events/referral")
async def ref_event(user=Depends(current_user)):
    await ref_event_payout()
    key, start, end = ref_event_period()
    cfg = await ref_cfg()
    mine = await db.referrals.find_one({"kind": "event", "new_id": user["user_id"], "status": "ok"}, {"_id": 0})
    n = await db.referrals.count_documents({"old_id": user["user_id"], "status": "ok", "ts": {"$gte": start, "$lt": end}})
    new_ok = now_ts() - created_ts(user) <= cfg["new_days"] * 86400
    return {"key": key, "start": start, "end": end, "coins": REF_EVENT_COINS, "prizes": REF_EVENT_PRIZES, "new_days": cfg["new_days"],
            "my_id": user.get("display_id"), "my_invites": n, "joined": bool(mine), "can_join": new_ok and not mine,
            "leaderboard": await ref_event_board(key)}


class RefJoinIn(BaseModel):
    inviter_id: str = Field(min_length=1, max_length=20)


@api.post("/events/referral/join")
async def ref_event_join(body: RefJoinIn, user=Depends(current_user)):
    raise HTTPException(403, "Only the official team or Referral panel holders can send referral coins")
    key, start, end = ref_event_period()
    cfg = await ref_cfg()
    old = await db.users.find_one({"display_id": body.inviter_id.strip()}, {"_id": 0, "password_hash": 0})
    me = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "password_hash": 0})
    reason = await referral_check(old, me, cfg)
    row = {"id": uuid.uuid4().hex, "kind": "event", "event_key": key, "agent_id": user["user_id"], "old_display": body.inviter_id.strip(),
           "new_display": me.get("display_id"), "old_id": (old or {}).get("user_id"), "new_id": me["user_id"], "ts": now_ts(),
           "status": "illegal" if reason else "ok", "reason": reason or "", "old_coins": 0 if reason else REF_EVENT_COINS, "new_coins": 0 if reason else REF_EVENT_COINS}
    if reason:
        await db.referrals.insert_one({**row})
        raise HTTPException(400, reason)
    try:
        await db.referrals.insert_one({**row})
    except Exception:
        raise HTTPException(400, "New user already rewarded")
    for uid, other in ((old["user_id"], me), (me["user_id"], old)):
        await db.users.update_one({"user_id": uid}, {"$inc": {"coins": REF_EVENT_COINS}})
        await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": uid, "kind": "referral", "coins": REF_EVENT_COINS, "diamonds": 0,
                                         "note": f"Invite & Earn with ID {other.get('display_id')}", "ts": now_ts()})
        msg = f"Invite & Earn: you received {REF_EVENT_COINS:,} coins (with ID {other.get('display_id')})."
        await notify_user(uid, "wallet", msg)
    return {"ok": True, "coins": REF_EVENT_COINS}



# ---------------- Golden Crystal gift pool (hourly) ----------------
def pool_key(ts: Optional[float] = None) -> int:
    return int((ts or now_ts()) // POOL_SECS)


POOL_BACKS = [(500, 45), (900, 35), (1000, 20)]


async def pool_gift_sent(room_id: str, user: dict, total: int, count: int) -> dict:
    key = pool_key()
    await db.gift_pools.update_one({"key": key}, {"$inc": {"amount": int(total)}, "$setOnInsert": {"candidates": [], "status": "open"}}, upsert=True)
    rolls = random.choices([v for v, _ in POOL_BACKS], weights=[w for _, w in POOL_BACKS], k=min(count, 9999))
    want = sum(rolls)
    p = await db.gift_pools.find_one_and_update({"key": key, "amount": {"$gte": want}}, {"$inc": {"amount": -want}}, return_document=True)
    if p is None:
        before = await db.gift_pools.find_one_and_update({"key": key}, [{"$set": {"amount": {"$max": [0, {"$subtract": ["$amount", want]}]}}}])
        want = max(0, min(want, int((before or {}).get("amount", 0))))
    back = want
    cand = False
    if 500 in rolls:
        res = await db.gift_pools.update_one({"key": key, "candidates.user_id": {"$ne": user["user_id"]}},
                                             {"$push": {"candidates": {"user_id": user["user_id"], "user": public_user(user), "ts": now_ts()}}})
        cand = bool(res.modified_count)
    if back:
        await db.users.update_one({"user_id": user["user_id"]}, {"$inc": {"coins": back}})
        await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": user["user_id"], "kind": "pool_back", "coins": back, "diamonds": 0, "note": "Golden Crystal coins back", "ts": now_ts()})
    if cand:
        await post_msg(room_id, "pool_candidate", f"got {back:,} coins back and became a Golden Crystal pool candidate!", user, {"back": back})
    else:
        await post_msg(room_id, "pool_back", f"got {back:,} coins back from Golden Crystal", user, {"back": back})
    return {"back": back, "candidate": cand, "rolls": rolls[:20]}


async def pool_settle():
    cur = pool_key()
    async for p in db.gift_pools.find({"status": "open", "key": {"$lt": cur}}, {"_id": 0}):
        if not (await db.gift_pools.update_one({"key": p["key"], "status": "open"}, {"$set": {"status": "settling"}})).modified_count:
            continue
        if not p.get("candidates"):
            await db.gift_pools.update_one({"key": cur}, {"$inc": {"amount": p.get("amount", 0)}, "$setOnInsert": {"candidates": [], "status": "open"}}, upsert=True)
            await db.gift_pools.update_one({"key": p["key"]}, {"$set": {"status": "rolled"}})
            continue
        w = random.choice(p["candidates"])
        amt = p.get("amount", 0)
        await db.users.update_one({"user_id": w["user_id"]}, {"$inc": {"coins": amt}})
        await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": w["user_id"], "kind": "pool", "coins": amt, "diamonds": 0, "note": "Golden Crystal pool winner", "ts": now_ts()})
        await db.gift_pools.update_one({"key": p["key"]}, {"$set": {"status": "settled", "winner": w, "settled_at": now_ts()}})
        msg = f"You won the Golden Crystal pool: {amt:,} coins!"
        await notify_user(w["user_id"], "wallet", msg)
        banner = {"type": "pool_win", "user": w["user"], "amount": amt}
        for rid, peers in list(ROOM_SOCKETS.items()):
            if not rid.startswith("sheep_"):
                await asyncio.gather(*(ws_send(ws, banner) for ws in list(peers.values())))


async def daily_reset():
    day = ist_day()
    try:
        res = await db.meta.find_one_and_update({"_id": "daily_reset", "day": {"$ne": day}}, {"$set": {"day": day, "ts": now_ts()}}, upsert=True)
    except Exception:
        return
    if res is None:
        return
    await db.rooms.update_many({}, {"$set": {"heat": 0, "points": {}, "treasure_gift": 0, "treasure_opened": 0}})
    await db.gift_banners.delete_many({"ts": {"$lt": now_ts() - 86400}})
    for rid in list(ROOM_SOCKETS.keys()):
        await notify(rid)
    logger.info(f"daily room/game reset done for {day}")


async def pool_loop():
    while True:
        try:
            await daily_reset()
            await expire_items()
            await pool_settle()
            await ref_event_payout()
            await vip_daily_payout()
        except Exception:
            logger.exception("pool settle failed")
        await asyncio.sleep(20)


@api.get("/pool")
async def pool_state(user=Depends(current_user)):
    key = pool_key()
    p = await db.gift_pools.find_one({"key": key}, {"_id": 0}) or {"amount": 0, "candidates": []}
    last = await db.gift_pools.find_one({"status": "settled"}, {"_id": 0}, sort=[("key", -1)])
    return {"amount": p.get("amount", 0), "ends_at": (key + 1) * POOL_SECS, "max": 0, "gift": POOL_GIFT, "backs": [v for v, _ in POOL_BACKS],
            "candidates": [c["user"] for c in p.get("candidates", [])],
            "last_winner": {"user": last["winner"]["user"], "amount": last.get("amount", 0)} if last else None}



# ---------------- owner history (referrals / recharge / VIP) ----------------
@api.get("/admin/history/referrals")
async def history_referrals(user=Depends(current_user)):
    require_ref_admin(user)
    since = now_ts() - 30 * 86400
    docs = await db.referrals.find({"ts": {"$gt": since}}, {"_id": 0, "new_devices": 0, "new_fps": 0}).sort("ts", -1).to_list(3000)
    daily = {}
    for d in docs:
        k = datetime.fromtimestamp(d["ts"], timezone.utc).strftime("%Y-%m-%d")
        x = daily.setdefault(k, {"day": k, "ok": 0, "illegal": 0, "coins": 0})
        x["ok" if d["status"] == "ok" else "illegal"] += 1
        x["coins"] += d.get("old_coins", 0) + d.get("new_coins", 0)
    us = await users_by_ids([d.get("agent_id") for d in docs[:300]])
    items = [{**d, "agent": public_user(us.get(d.get("agent_id")))} for d in docs[:300]]
    return {"daily": sorted(daily.values(), key=lambda x: x["day"], reverse=True), "items": items}


@api.get("/admin/history/payments")
async def history_payments(kind: str = Query("coins"), user=Depends(current_user)):
    require_owner(user)
    if kind not in ("coins", "vip"):
        raise HTTPException(400, "Invalid kind")
    docs = await db.payments.find({"kind": kind}, {"_id": 0}).sort("created_at", -1).to_list(500)
    us = await users_by_ids([d.get("user_id") for d in docs])
    paid = [d for d in docs if d.get("status") == "paid"]
    return {"total_inr": sum(d.get("inr", 0) for d in paid), "paid_count": len(paid),
            "items": [{**{k: d.get(k) for k in ("order_id", "kind", "inr", "coins", "level", "to_display_id", "status", "method", "utr", "created_at", "paid_at")},
                       "user": public_user(us.get(d.get("user_id")))} for d in docs]}



# ---------------- VIP daily coins ----------------
class VipDailyIn(BaseModel):
    daily: Dict[str, int]


@api.get("/admin/vip-daily")
async def get_vip_daily(user=Depends(current_user)):
    require_ref_admin(user)
    return {str(v["level"]): int(v.get("daily_coins", 0)) for v in SETTINGS.get("vip_levels", [])}


@api.put("/admin/vip-daily")
async def set_vip_daily(body: VipDailyIn, user=Depends(current_user)):
    require_ref_admin(user)
    levels = SETTINGS.get("vip_levels", [])
    for v in levels:
        amt = body.daily.get(str(v["level"]))
        if amt is not None:
            v["daily_coins"] = max(0, min(int(amt), 100_000_000))
    await db.app_settings.update_one({"key": "global"}, {"$set": {"vip_levels": levels}}, upsert=True)
    return {str(v["level"]): int(v.get("daily_coins", 0)) for v in levels}


async def vip_daily_payout():
    day = ist_day()
    amounts = {v["level"]: int(v.get("daily_coins", 0)) for v in SETTINGS.get("vip_levels", []) if v.get("daily_coins")}
    if not amounts:
        return
    q = {"vip_level": {"$in": list(amounts)}, "vip_expires_at": {"$gt": now_ts()}, "vip_daily_day": {"$ne": day}, "banned": {"$ne": True}}
    async for u in db.users.find(q, {"_id": 0, "user_id": 1, "vip_level": 1}).limit(2000):
        amt = amounts.get(u["vip_level"], 0)
        res = await db.users.update_one({"user_id": u["user_id"], "vip_daily_day": {"$ne": day}}, {"$set": {"vip_daily_day": day}, "$inc": {"coins": amt}})
        if not res.modified_count:
            continue
        await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": u["user_id"], "kind": "vip_daily", "coins": amt, "diamonds": 0, "note": f"VIP {u['vip_level']} daily coins", "ts": now_ts()})
        msg = f"VIP {u['vip_level']} daily reward: {amt:,} coins added to your wallet."
        await notify_user(u["user_id"], "wallet", msg)


# ---------------- backpack ----------------
@api.get("/me/backpack")
async def backpack(user=Depends(current_user)):
    owned = user.get("owned", [])
    eq = user.get("equipped") or {}
    items = await db.store_items.find({"item_id": {"$in": owned}, "deleted": {"$ne": True}}, {"_id": 0}).to_list(500) if owned else []
    out = [{**i, "equipped": (eq.get(i["type"]) or {}).get("item_id") == i["item_id"]} for i in items]
    vents = [v for v in video_entries_view(user)["items"] if v.get("expires_at")] if "video_entries_view" in globals() else []
    vl = user.get("vip_level", 0) if vip_alive(user) else 0
    v = next((x for x in SETTINGS.get("vip_levels", []) if x["level"] == vl), None) if vl else None
    vip = {"level": vl, "expires_at": user.get("vip_expires_at"), "badge": (v or {}).get("badge", ""),
           "items": [{"slot": k, "url": vip_slot_url(v, vl, k), "equipped": (eq.get(k) or {}).get("item_id") == f"vip{vl}"} for k in ("frame", "entry", "card") if vip_slot_url(v, vl, k)]} if vl else None
    gifts = await db.gift_logs.aggregate([{"$match": {"to_id": user["user_id"], "gift_id": {"$exists": True}}},
                                          {"$group": {"_id": "$gift_id", "count": {"$sum": "$count"}, "total": {"$sum": "$total"}, "gift": {"$last": "$gift"}}},
                                          {"$sort": {"total": -1}}, {"$limit": 200}]).to_list(200)
    vo = dict(user.get("vip_owned") or {})
    if vl and str(vl) not in vo:
        vo[str(vl)] = user.get("vip_expires_at") or 0
    vips = []
    for k, exp in sorted(vo.items(), key=lambda x: -int(x[0])):
        lv = int(k)
        if exp and exp < now_ts() and user.get("role") != "owner":
            continue
        cfg = next((x for x in SETTINGS.get("vip_levels", []) if x["level"] == lv), None)
        vips.append({"level": lv, "expires_at": exp, "badge": (cfg or {}).get("badge", ""),
                     "items": [{"slot": sl, "url": vip_slot_url(cfg, lv, sl), "equipped": (eq.get(sl) or {}).get("item_id") == f"vip{lv}"} for sl in ("frame", "entry", "card") if vip_slot_url(cfg, lv, sl)]})
    return {"items": out, "video_entries": vents, "video_entry_on": user.get("video_entry_on"), "vip": vip, "vips": vips,
            "gifts": [{"id": g["_id"], "count": g["count"], "total": g["total"], "gift": g.get("gift")} for g in gifts]}


class VipItemIn(BaseModel):
    level: int = Field(ge=1, le=9)
    slot: str
    on: bool


@api.post("/me/backpack/vip-item")
async def vip_item_toggle(body: VipItemIn, user=Depends(current_user)):
    if body.slot not in ("frame", "entry", "card"):
        raise HTTPException(400, "Invalid slot")
    exp = (user.get("vip_owned") or {}).get(str(body.level)) or (user.get("vip_expires_at") if user.get("vip_level") == body.level else 0)
    if user.get("role") != "owner" and (exp or 0) < now_ts():
        raise HTTPException(400, "This VIP has expired")
    cfg = next((x for x in SETTINGS.get("vip_levels", []) if x["level"] == body.level), None)
    if body.on:
        await db.users.update_one({"user_id": user["user_id"]}, {"$set": {f"equipped.{body.slot}": {"item_id": f"vip{body.level}", "url": vip_slot_url(cfg, body.level, body.slot)}}})
    else:
        await db.users.update_one({"user_id": user["user_id"], f"equipped.{body.slot}.item_id": f"vip{body.level}"}, {"$unset": {f"equipped.{body.slot}": ""}})
    return {"ok": True}


# ---------------- startup ----------------
async def fix_vip_frames():
    async for u in db.users.find({"vip": True, "vip_level": {"$gt": 0}, "vip_expires_at": {"$gt": now_ts()}, "equipped.frame": {"$exists": False}}, {"_id": 0, "user_id": 1, "vip_level": 1}):
        v = next((x for x in SETTINGS.get("vip_levels", []) if x["level"] == u["vip_level"]), None)
        await db.users.update_one({"user_id": u["user_id"]}, {"$set": {"equipped.frame": {"item_id": f"vip{u['vip_level']}", "url": vip_slot_url(v, u["vip_level"], "frame")}}})


async def seed():
    await db.users.create_index("email", unique=True)
    await db.game_rounds.create_index("round_no", unique=True)
    await db.game_bets.create_index([("round_no", 1), ("user_id", 1)])
    await db.couple_requests.create_index("pair", unique=True, partialFilterExpression={"status": "pending"})
    await db.users.create_index("user_id", unique=True)
    await db.users.create_index("display_id")
    await db.users.create_index("phone", unique=True, sparse=True)
    await db.user_sessions.create_index("session_token")
    await db.login_attempts.create_index("identifier")
    await db.rooms.create_index("room_id", unique=True)
    await db.room_presence.create_index([("room_id", 1), ("user_id", 1)], unique=True)
    await db.room_messages.create_index([("room_id", 1), ("ts", -1)])
    await db.seat_requests.create_index([("room_id", 1), ("status", 1)])
    await db.follows.create_index([("follower_id", 1), ("following_id", 1)], unique=True)
    await db.dms.create_index([("conv_id", 1), ("ts", -1)])
    await db.files.create_index("storage_path")
    await db.songs.create_index("song_id", unique=True)
    await db.covers.create_index("cover_id", unique=True)

    email = os.environ["ADMIN_EMAIL"].lower()
    owner = await db.users.find_one({"email": email}, {"_id": 0})
    if owner is None:
        owner = await create_user(email, "Owner", "", hash_password(os.environ["ADMIN_PASSWORD"]), role="owner")
    for s in SAMPLE_SONGS:
        if not await db.songs.find_one({"song_id": s["song_id"]}):
            await db.songs.insert_one({**s, "uploaded_by": owner["user_id"], "sample": True, "created_at": now_iso()})
    if await db.rooms.count_documents({}) == 0:
        for r in SAMPLE_ROOMS:
            await db.rooms.insert_one({"room_id": uuid.uuid4().hex, "display_id": await unique_display_id("rooms"), **r,
                                       "owner_id": owner["user_id"], "locked": False, "pin_hash": None, "heat": random.randint(100, 3000),
                                       "seats": empty_seats(), "queue": [], "current_song": None, "created_at": now_iso()})
    if OWNER_EMAILS:
        await db.users.update_many({"email": {"$in": list(OWNER_EMAILS)}}, {"$set": {"role": "owner", "vip": True}})
    # one room per user: hand extra sample rooms to demo hosts
    owner_rooms = await db.rooms.find({"owner_id": owner["user_id"]}, {"_id": 0, "room_id": 1, "name": 1}).to_list(50)
    if len(owner_rooms) > 1:
        for r in owner_rooms[1:]:
            slug = "".join(ch for ch in r["name"].lower() if ch.isalnum())[:20] or uuid.uuid4().hex[:6]
            em = f"host.{slug}@starvibe.app"
            host = await db.users.find_one({"email": em}, {"_id": 0})
            if not host:
                host = await create_user(em, f"{r['name']} Host")
            await db.rooms.update_one({"room_id": r["room_id"]}, {"$set": {"owner_id": host["user_id"]}})
    await db.store_items.create_index("item_id", unique=True)
    async for r in db.rooms.find({"$expr": {"$not": {"$in": [{"$size": "$seats"}, [9, 13, 17]]}}}, {"_id": 0, "room_id": 1, "seats": 1}):
        seats = (r["seats"] + empty_seats())[:SEAT_COUNT]
        for i, s in enumerate(seats):
            s["index"] = i
        await db.rooms.update_one({"room_id": r["room_id"]}, {"$set": {"seats": seats}})
    await db.notifications.create_index([("user_id", 1), ("ts", -1)])
    await db.gift_logs.create_index("ts")
    await db.gift_logs.create_index([("to_id", 1), ("ts", -1)])
    await db.gift_logs.create_index([("from_id", 1), ("ts", -1)])
    await db.gift_logs.create_index([("room_id", 1), ("ts", -1)])
    await db.room_presence.create_index([("room_id", 1), ("last_seen", -1)])
    await db.room_presence.create_index([("user_id", 1), ("last_seen", -1)])
    await db.room_presence.create_index("last_seen")
    await db.covers.create_index([("user_id", 1), ("created_at", -1)])
    await db.covers.create_index("created_at")
    await db.cover_gifts.create_index([("cover_id", 1), ("ts", -1)])
    await db.devices.create_index([("device_id", 1), ("user_id", 1)], unique=True)
    await db.devices.create_index("user_id")
    await db.devices.create_index("fp")
    await db.gift_pools.create_index("key", unique=True)
    await db.referrals.create_index("new_fps")
    await db.referrals.create_index("new_devices")
    await db.referrals.create_index("ts")
    await db.notifications.update_many({"type": "gift", "text": {"$not": {"$regex": "your song"}}}, {"$set": {"type": "room_gift"}})
    await db.referrals.create_index("new_id", unique=True, partialFilterExpression={"status": "ok"})
    await db.referrals.create_index([("agent_id", 1), ("ts", -1)])
    await db.gift_logs.create_index([("to_id", 1), ("gift_id", 1)])
    await db.cover_comments.create_index([("cover_id", 1), ("ts", 1)])
    await db.follows.create_index("following_id")
    await db.wallet_logs.create_index([("user_id", 1), ("ts", -1)])
    await db.seat_invites.create_index([("room_id", 1), ("user_id", 1), ("status", 1)])
    await db.seat_requests.create_index([("room_id", 1), ("user_id", 1), ("status", 1)])
    await db.payments.create_index("utr", unique=True, sparse=True)
    await db.payments.create_index("order_id", unique=True)
    await db.checkins.create_index([("user_id", 1), ("day", 1)], unique=True)
    await db.family_checkins.create_index([("user_id", 1), ("day", 1)], unique=True)
    await db.family_checkins.create_index([("family_id", 1), ("day", 1)])
    await db.cron_runs.create_index("run_id", unique=True)
    await db.users.update_many({"role": {"$ne": "owner"}, "vip_expires_at": {"$exists": False}, "$or": [{"vip": True}, {"vip_level": {"$gt": 0}}]},
                               {"$set": {"vip_expires_at": now_ts() + VIP_DAYS * 86400, "vip_reminded": []}})
    await db.profile_visits.create_index([("visitor_id", 1), ("user_id", 1), ("day", 1)], unique=True)


@app.on_event("startup")
async def startup():
    s = await db.app_settings.find_one({"key": "global"}, {"_id": 0, "key": 0})
    if s:
        SETTINGS.update(s)
    await seed()
    await fix_vip_frames()
    asyncio.create_task(pool_loop())
    try:
        await asyncio.to_thread(init_storage)
        logger.info("Storage initialized")
    except Exception as e:
        logger.error(f"Storage init failed: {e}")



# ---------------- Sheep Fight (1v1 / 2v2 live game) ----------------
SHEEP_TYPES = {1: {"w": 1, "cost": 0, "dmg": 3, "v": 16.0, "len": 6.5}, 2: {"w": 2, "cost": 0, "dmg": 5, "v": 14.0, "len": 8.0},
               3: {"w": 3, "cost": 0, "dmg": 8, "v": 12.0, "len": 9.5}, 4: {"w": 5, "cost": 0, "dmg": 12, "v": 10.0, "len": 11.5}}
SHEEP_LANES, SHEEP_FIELD, SHEEP_PUSH_V = 5, 100.0, 11.0
SHEEP_ENERGY_MAX, SHEEP_REGEN, SHEEP_TICK = 100.0, 9.0, 0.05
SHEEP_TIME, SHEEP_COUNTDOWN, SHEEP_BOT_WAIT = 180, 3, 25
SHEEP_COOLDOWN = 2.0
SHEEP_QUEUE_LEN = 3
SHEEP_PARTIES: Dict[str, dict] = {}
SHEEP_NEED = {"1v1": 2, "2v2": 4}
SHEEP_QUEUE: Dict[str, list] = {"1v1": [], "2v2": []}
SHEEP_MATCHES: Dict[str, dict] = {}
SHEEP_SOCKETS: Dict[str, Dict[str, WebSocket]] = {}
SHEEP_LOCK = asyncio.Lock()


class SheepQueueIn(BaseModel):
    mode: str = "1v1"
    bots: bool = False


def sheep_rand() -> int:
    return random.choices([1, 2, 3, 4], weights=[35, 30, 22, 13])[0]


def sheep_len(size: int) -> float:
    return SHEEP_TYPES[size]["len"]


def sheep_public(m: dict) -> dict:
    return {"match_id": m["id"], "mode": m["mode"], "status": m["status"], "players": m["players"], "score": m["score"], "winner": m.get("winner"),
            "lanes": SHEEP_LANES, "field": SHEEP_FIELD, "types": SHEEP_TYPES, "energy_max": SHEEP_ENERGY_MAX, "cooldown_s": SHEEP_COOLDOWN,
            "ends": m.get("ends"), "starts": m["starts"]}


async def sheep_create(mode: str, uids: list) -> dict:
    us = await users_by_ids([u for u in uids if not u.startswith("bot_")])
    bot_names = ["Shaun", "Dolly", "Woolly", "Lamby", "Fluffy", "Cotton"]
    players = []
    for i, uid in enumerate(uids):
        team = "A" if i % 2 == 0 else "B"
        if uid.startswith("bot_"):
            pu = {"user_id": uid, "name": f"{random.choice(bot_names)} (Bot)", "picture": "", "display_id": ""}
        else:
            pu = public_user(us.get(uid)) or {"user_id": uid, "name": "Player"}
        players.append({"user_id": uid, "team": team, "bot": uid.startswith("bot_"), "user": pu})
    mid = uuid.uuid4().hex[:12]
    t = now_ts()
    m = {"id": mid, "mode": mode, "players": players, "score": {"A": 100, "B": 100}, "sheep": [], "energy": {p["user_id"]: SHEEP_ENERGY_MAX for p in players},
         "status": "countdown", "starts": t + SHEEP_COUNTDOWN, "ends": t + SHEEP_COUNTDOWN + SHEEP_TIME, "seq": 0, "bot_next": {},
         "queue": {p["user_id"]: [sheep_rand() for _ in range(SHEEP_QUEUE_LEN)] for p in players}, "cooldown": {}, "hits": []}
    SHEEP_MATCHES[mid] = m
    for p in players:
        if not p["bot"]:
            await db.room_presence.update_one({"room_id": f"sheep_{mid}", "user_id": p["user_id"]},
                                              {"$set": {"allowed": True, "last_seen": t, "entered_at": t}}, upsert=True)
    asyncio.create_task(sheep_loop(mid))
    return m


def sheep_deploy(m: dict, uid: str, lane: int, size: int = 0) -> str:
    p = next((x for x in m["players"] if x["user_id"] == uid), None)
    if not p or not 0 <= lane < SHEEP_LANES or m["status"] != "playing":
        return "invalid"
    if m["cooldown"].get(uid, 0) > time.time():
        return "cooldown"
    size = m["queue"][uid][0]
    team = p["team"]
    base = 0.0 if team == "A" else SHEEP_FIELD
    L = sheep_len(size)
    if any(s["lane"] == lane and s["team"] == team and abs(s["y"] - base) < (sheep_len(s["size"]) + L) / 2 for s in m["sheep"]):
        return "space"
    m["queue"][uid] = m["queue"][uid][1:] + [sheep_rand()]
    m["cooldown"][uid] = time.time() + SHEEP_COOLDOWN
    m["seq"] += 1
    m["sheep"].append({"id": m["seq"], "lane": lane, "team": team, "size": size, "w": SHEEP_TYPES[size]["w"], "y": base, "by": uid})
    return "ok"


def sheep_gap(a: dict, b: dict) -> float:
    return (sheep_len(a["size"]) + sheep_len(b["size"])) / 2


def sheep_settle(lst: list, sign: int):
    for i in range(1, len(lst)):
        lim = lst[i - 1]["y"] - sign * sheep_gap(lst[i - 1], lst[i])
        if (sign > 0 and lst[i]["y"] > lim) or (sign < 0 and lst[i]["y"] < lim):
            lst[i]["y"] = lim


def sheep_chain(lst: list, sign: int) -> list:
    out = [lst[0]]
    for s in lst[1:]:
        if abs(out[-1]["y"] - s["y"]) <= sheep_gap(out[-1], s) + 1.0:
            out.append(s)
        else:
            break
    return out


def sheep_step_lane(m: dict, lane: int, dt: float):
    A = sorted([s for s in m["sheep"] if s["lane"] == lane and s["team"] == "A"], key=lambda s: -s["y"])
    B = sorted([s for s in m["sheep"] if s["lane"] == lane and s["team"] == "B"], key=lambda s: s["y"])
    for s in A + B:
        s["push"] = False
    prev = (A[0]["y"], B[0]["y"]) if A and B else None
    for s in A:
        s["y"] += SHEEP_TYPES[s["size"]]["v"] * dt
    for s in B:
        s["y"] -= SHEEP_TYPES[s["size"]]["v"] * dt
    sheep_settle(A, 1)
    sheep_settle(B, -1)
    if not (A and B) or B[0]["y"] - A[0]["y"] >= sheep_gap(A[0], B[0]):
        return
    a0, b0 = A[0], B[0]
    la, lb = sheep_len(a0["size"]), sheep_len(b0["size"])
    was_touching = prev[1] - prev[0] <= sheep_gap(a0, b0) + 0.05
    ca, cb = sheep_chain(A, 1), sheep_chain(B, -1)
    wa, wb = sum(s["w"] for s in ca), sum(s["w"] for s in cb)
    ratio = (wa - wb) / (wa + wb)
    vp = SHEEP_PUSH_V * max(-1.0, min(1.0, ratio * 2.4))
    if was_touching:
        boundary = prev[0] + la / 2 + vp * dt
    else:
        boundary = ((prev[0] + la / 2) + (prev[1] - lb / 2)) / 2
        m["hits"].append({"lane": lane, "y": round(boundary, 1)})
    a0["y"], b0["y"] = boundary - la / 2, boundary + lb / 2
    sheep_settle(A, 1)
    sheep_settle(B, -1)
    for s in ca + cb:
        s["push"] = True


def sheep_bot(m: dict, p: dict, t: float):
    uid = p["user_id"]
    if t < m["bot_next"].get(uid, 0) or m["cooldown"].get(uid, 0) > t:
        return
    m["bot_next"][uid] = t + random.uniform(0.2, 1.6)
    enemy = "B" if p["team"] == "A" else "A"
    threat = [sum(s["w"] for s in m["sheep"] if s["lane"] == ln and s["team"] == enemy) for ln in range(SHEEP_LANES)]
    lanes = list(range(SHEEP_LANES))
    random.shuffle(lanes)
    if any(threat) and random.random() < 0.65:
        lanes.sort(key=lambda ln: -threat[ln])
    for ln in lanes:
        if sheep_deploy(m, uid, ln) != "space":
            break


async def sheep_broadcast(mid: str, data: dict):
    socks = list(SHEEP_SOCKETS.get(mid, {}).values())
    if socks:
        await asyncio.gather(*(ws_send(ws, data) for ws in socks))


async def sheep_loop(mid: str):
    m = SHEEP_MATCHES[mid]
    while m["status"] != "over":
        await asyncio.sleep(SHEEP_TICK)
        try:
            await sheep_tick(mid, m)
        except Exception:
            logger.exception("sheep tick failed %s", mid)
    await asyncio.sleep(120)
    SHEEP_MATCHES.pop(mid, None)


async def sheep_tick(mid: str, m: dict):
    if True:
        t = time.time()
        scored = []
        m["hits"] = []
        if m["status"] == "countdown":
            if t >= m["starts"]:
                m["status"] = "playing"
        else:
            for p in m["players"]:
                if p["bot"]:
                    sheep_bot(m, p, t)
            for ln in range(SHEEP_LANES):
                sheep_step_lane(m, ln, SHEEP_TICK)
            keep = []
            for s in m["sheep"]:
                d = SHEEP_TYPES[s["size"]]["dmg"]
                if s["team"] == "A" and s["y"] >= SHEEP_FIELD:
                    m["score"]["B"] = max(0, m["score"]["B"] - d)
                    scored.append({"team": "A", "lane": s["lane"], "dmg": d})
                elif s["team"] == "B" and s["y"] <= 0:
                    m["score"]["A"] = max(0, m["score"]["A"] - d)
                    scored.append({"team": "B", "lane": s["lane"], "dmg": d})
                elif (s["team"] == "A" and s["y"] < -sheep_len(s["size"])) or (s["team"] == "B" and s["y"] > SHEEP_FIELD + sheep_len(s["size"])):
                    pass
                else:
                    keep.append(s)
            m["sheep"] = keep
            if m["score"]["A"] <= 0 or m["score"]["B"] <= 0 or t >= m["ends"]:
                a, b = m["score"]["A"], m["score"]["B"]
                m["winner"] = "A" if a > b else "B" if b > a else "draw"
                m["status"] = "over"
                await db.sheep_matches.insert_one({"id": mid, "mode": m["mode"], "players": [p["user_id"] for p in m["players"]],
                                                   "teams": {p["user_id"]: p["team"] for p in m["players"]}, "score": m["score"], "winner": m["winner"], "ts": now_ts()})
        await sheep_broadcast(mid, {"type": "state", "status": m["status"], "score": m["score"], "winner": m.get("winner"), "now": t, "ends": m["ends"], "starts": m["starts"],
                                    "energy": m["energy"], "cooldown": {u: round(v - t, 2) for u, v in m["cooldown"].items() if v > t},
                                    "next": {u: q[0] for u, q in m["queue"].items()}, "queue": m["queue"], "scored": scored, "hits": m["hits"],
                                    "sheep": [{"id": s["id"], "lane": s["lane"], "team": s["team"], "size": s["size"], "y": round(s["y"], 2), "push": bool(s.get("push"))} for s in m["sheep"]]})


def sheep_find_match(uid: str) -> Optional[dict]:
    return next((m for m in SHEEP_MATCHES.values() if m["status"] != "over" and any(p["user_id"] == uid for p in m["players"])), None)


@api.post("/sheep/queue")
async def sheep_queue_join(body: SheepQueueIn, user=Depends(current_user)):
    mode = body.mode if body.mode in SHEEP_NEED else "1v1"
    uid = user["user_id"]
    async with SHEEP_LOCK:
        m = sheep_find_match(uid)
        if m:
            return {"status": "matched", "match_id": m["id"]}
        for q in SHEEP_QUEUE.values():
            q[:] = [e for e in q if e["uid"] != uid]
        if body.bots:
            m = await sheep_create(mode, [uid] + [f"bot_{uuid.uuid4().hex[:6]}" for _ in range(SHEEP_NEED[mode] - 1)])
            return {"status": "matched", "match_id": m["id"]}
        q = SHEEP_QUEUE[mode]
        q.append({"uid": uid, "ts": now_ts()})
        if len(q) >= SHEEP_NEED[mode]:
            group = [e["uid"] for e in q[:SHEEP_NEED[mode]]]
            del q[:SHEEP_NEED[mode]]
            m = await sheep_create(mode, group)
            return {"status": "matched", "match_id": m["id"]}
    return {"status": "waiting", "waiting": len(SHEEP_QUEUE[mode]), "need": SHEEP_NEED[mode]}


@api.get("/sheep/queue")
async def sheep_queue_status(user=Depends(current_user)):
    uid = user["user_id"]
    async with SHEEP_LOCK:
        m = sheep_find_match(uid)
        if m:
            return {"status": "matched", "match_id": m["id"]}
        for mode, q in SHEEP_QUEUE.items():
            e = next((x for x in q if x["uid"] == uid), None)
            if e:
                if now_ts() - e["ts"] >= SHEEP_BOT_WAIT:
                    group = [x["uid"] for x in q[:SHEEP_NEED[mode]]]
                    del q[:len(group)]
                    m = await sheep_create(mode, group + [f"bot_{uuid.uuid4().hex[:6]}" for _ in range(SHEEP_NEED[mode] - len(group))])
                    return {"status": "matched", "match_id": m["id"]}
                return {"status": "waiting", "mode": mode, "waiting": len(q), "need": SHEEP_NEED[mode], "waited": int(now_ts() - e["ts"]), "bot_after": SHEEP_BOT_WAIT}
    return {"status": "idle"}


@api.delete("/sheep/queue")
async def sheep_queue_leave(user=Depends(current_user)):
    async with SHEEP_LOCK:
        for q in SHEEP_QUEUE.values():
            q[:] = [e for e in q if e["uid"] != user["user_id"]]
    return {"ok": True}


class SheepPartyIn(BaseModel):
    mode: str = "1v1"


class SheepInviteIn(BaseModel):
    user_ids: list = Field(min_length=1, max_length=10)


def party_view(pt: dict) -> dict:
    return {k: pt[k] for k in ("party_id", "mode", "host", "members", "need", "match_id")}


async def get_party(pid: str) -> dict:
    pt = SHEEP_PARTIES.get(pid)
    if not pt:
        raise HTTPException(404, "Game invite expired")
    return pt


@api.post("/sheep/party")
async def sheep_party_create(body: SheepPartyIn, user=Depends(current_user)):
    mode = body.mode if body.mode in SHEEP_NEED else "1v1"
    pid = uuid.uuid4().hex[:10]
    SHEEP_PARTIES[pid] = {"party_id": pid, "mode": mode, "host": user["user_id"], "members": [public_user(user)], "need": SHEEP_NEED[mode], "match_id": None, "ts": now_ts()}
    return party_view(SHEEP_PARTIES[pid])


@api.get("/sheep/party/{pid}")
async def sheep_party_get(pid: str, user=Depends(current_user)):
    return party_view(await get_party(pid))


@api.post("/sheep/party/{pid}/join")
async def sheep_party_join(pid: str, user=Depends(current_user)):
    pt = await get_party(pid)
    if pt["match_id"]:
        return party_view(pt)
    if not any(m["user_id"] == user["user_id"] for m in pt["members"]):
        if len(pt["members"]) >= pt["need"]:
            raise HTTPException(400, "This game is full")
        pt["members"].append(public_user(user))
    return party_view(pt)


@api.post("/sheep/party/{pid}/leave")
async def sheep_party_leave(pid: str, user=Depends(current_user)):
    pt = await get_party(pid)
    pt["members"] = [m for m in pt["members"] if m["user_id"] != user["user_id"]]
    if user["user_id"] == pt["host"] or not pt["members"]:
        SHEEP_PARTIES.pop(pid, None)
    return {"ok": True}


@api.post("/sheep/party/{pid}/invite")
async def sheep_party_invite(pid: str, body: SheepInviteIn, user=Depends(current_user)):
    pt = await get_party(pid)
    for uid in dict.fromkeys(str(i) for i in body.user_ids):
        if uid == user["user_id"] or not await db.users.find_one({"user_id": uid}, {"_id": 1}):
            continue
        await db.dms.insert_one({"id": uuid.uuid4().hex, "conv_id": conv_id(user["user_id"], uid), "from_id": user["user_id"], "to_id": uid,
                                 "text": f"[[sheep:{pid}|{pt['mode']}]]", "read": False, "ts": now_ts()})
        await notify_user(uid, "system", f"invited you to play Sheep Fight ({pt['mode']})", user, pid)
    return {"ok": True}


@api.post("/sheep/party/{pid}/start")
async def sheep_party_start(pid: str, user=Depends(current_user)):
    pt = await get_party(pid)
    if pt["host"] != user["user_id"]:
        raise HTTPException(403, "Only the host can start")
    if not pt["match_id"]:
        humans = [m["user_id"] for m in pt["members"]]
        order = [0, 2, 1, 3] if pt["mode"] == "2v2" else [0, 1]
        slots = [None] * pt["need"]
        for uid, idx in zip(humans, order):
            slots[idx] = uid
        slots = [u or f"bot_{uuid.uuid4().hex[:6]}" for u in slots]
        m = await sheep_create(pt["mode"], slots)
        pt["match_id"] = m["id"]
    return party_view(pt)


@api.get("/sheep/match/{mid}")
async def sheep_match(mid: str, user=Depends(current_user)):
    m = SHEEP_MATCHES.get(mid)
    if not m:
        raise HTTPException(404, "Match not found or finished")
    return sheep_public(m) | {"me": user["user_id"]}


@api.get("/sheep/stats")
async def sheep_stats(user=Depends(current_user)):
    uid = user["user_id"]
    docs = await db.sheep_matches.find({"players": uid, "ts": {"$gte": period_start("today")}}, {"_id": 0}).sort("ts", -1).to_list(200)
    wins = sum(1 for d in docs if d["winner"] == d["teams"].get(uid))
    return {"played": len(docs), "wins": wins, "losses": sum(1 for d in docs if d["winner"] not in ("draw", d["teams"].get(uid)))}


@app.websocket("/api/ws/sheep/{mid}")
async def sheep_ws(websocket: WebSocket, mid: str):
    uid = await resolve_user_id(websocket.cookies, websocket.headers)
    if not uid:
        tok = websocket.query_params.get("token")
        uid = jwt_user_id(tok) or await session_user_id(tok)
    await websocket.accept()
    m = SHEEP_MATCHES.get(mid)
    if not uid or not m:
        await websocket.close(code=4404)
        return
    SHEEP_SOCKETS.setdefault(mid, {})[uid] = websocket
    try:
        while True:
            msg = await websocket.receive_json()
            if msg.get("type") == "deploy":
                lane = int(msg.get("lane", -1))
                res = sheep_deploy(m, uid, lane)
                if res != "ok":
                    await ws_send(websocket, {"type": "deny", "reason": res, "lane": lane})
            elif msg.get("type") == "emote":
                await sheep_broadcast(mid, {"type": "emote", "from": uid, "emote": str(msg.get("emote", ""))[:60]})
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        if SHEEP_SOCKETS.get(mid, {}).get(uid) is websocket:
            del SHEEP_SOCKETS[mid][uid]


# ---------------- group chats + red packets ----------------
GROUP_MAX = 500
RED_TTL = 24 * 3600
GROUP_CATS = ("Followers", "Games", "Leisure", "Hobbies", "Locals", "Classmates", "Relatives & Friends", "Making Friends", "Teaching", "Industry Networking", "Learning")


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    category: str = "Making Friends"
    description: str = Field("", max_length=200)


class GroupMsgIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


class GroupInviteIn(BaseModel):
    user_ids: list = Field(min_length=1, max_length=GROUP_MAX)


class RedIn(BaseModel):
    total: int = Field(ge=1, le=100_000_000)
    qty: int = Field(ge=1, le=GROUP_MAX)
    mode: str = "lucky"
    wish: str = Field("Best wishes", max_length=60)


def group_view(g: dict, uid: str) -> dict:
    return {k: g.get(k) for k in ("group_id", "display_id", "name", "category", "description", "avatar", "owner_id", "created_at", "last_text", "last_ts")} | {
        "member_count": len(g.get("members", [])), "max": GROUP_MAX, "is_member": uid in g.get("members", []), "is_owner": g.get("owner_id") == uid}


async def get_group(gid: str) -> dict:
    g = await db.groups.find_one({"group_id": gid}, {"_id": 0})
    if not g:
        raise HTTPException(404, "Group not found")
    return g


async def member_group(gid: str, user: dict) -> dict:
    g = await get_group(gid)
    if user["user_id"] not in g["members"]:
        raise HTTPException(403, "Join this group first")
    return g


async def group_post(gid: str, kind: str, text: str, user: Optional[dict] = None, extra: Optional[dict] = None):
    doc = {"id": uuid.uuid4().hex, "group_id": gid, "type": kind, "text": text, "ts": now_ts(), "user": public_user(user) if user else None, **(extra or {})}
    await db.group_msgs.insert_one(doc)
    await db.groups.update_one({"group_id": gid}, {"$set": {"last_text": text if kind != "red" else "[Red Packet]", "last_ts": doc["ts"]}})


async def add_members(g: dict, uid: str) -> bool:
    res = await db.groups.update_one({"group_id": g["group_id"], "members": {"$ne": uid}, f"members.{GROUP_MAX - 1}": {"$exists": False}}, {"$push": {"members": uid}})
    if not res.modified_count:
        fresh = await get_group(g["group_id"])
        if uid in fresh["members"]:
            return False
        raise HTTPException(400, f"Group is full ({GROUP_MAX} members)")
    return True


@api.get("/me/gifs")
async def my_gifs(user=Depends(current_user)):
    u = await db.users.find_one({"user_id": user["user_id"]}, {"_id": 0, "gifs": 1})
    return (u or {}).get("gifs", [])


@api.post("/me/gifs")
async def add_gif(file: UploadFile = File(...), user=Depends(current_user)):
    url = await save_upload(file, "gifs", user["user_id"], "image/")
    await db.users.update_one({"user_id": user["user_id"]}, {"$push": {"gifs": {"$each": [url], "$position": 0, "$slice": 80}}})
    return {"url": url}


@api.delete("/me/gifs")
async def del_gif(url: str, user=Depends(current_user)):
    await db.users.update_one({"user_id": user["user_id"]}, {"$pull": {"gifs": url}})
    return {"ok": True}


@api.get("/groups")
async def list_groups(scope: str = "mine", q: str = "", user=Depends(current_user)):
    query = {"members": user["user_id"]} if scope == "mine" else {}
    if q.strip():
        query["$or"] = [{"name": {"$regex": re_escape(q.strip()), "$options": "i"}}, {"display_id": q.strip()}]
    docs = await db.groups.find(query, {"_id": 0}).sort("last_ts", -1).to_list(200)
    return [group_view(g, user["user_id"]) for g in docs]


def re_escape(s: str) -> str:
    import re
    return re.escape(s)


@api.post("/groups")
async def create_group(body: GroupIn, user=Depends(current_user)):
    if not body.name.strip():
        raise HTTPException(400, "Group name is required")
    if await db.groups.count_documents({"owner_id": user["user_id"]}) >= 10:
        raise HTTPException(400, "You can create up to 10 groups")
    g = {"group_id": uuid.uuid4().hex, "display_id": await unique_display_id("groups"), "name": body.name.strip(),
         "category": body.category if body.category in GROUP_CATS else "Making Friends", "description": body.description.strip(),
         "avatar": user.get("picture", ""), "owner_id": user["user_id"], "members": [user["user_id"]], "created_at": now_iso(), "last_ts": now_ts(), "last_text": ""}
    await db.groups.insert_one(g)
    await group_post(g["group_id"], "system", f"{user['name']} created the group")
    return group_view(g, user["user_id"])


@api.get("/groups/{gid}")
async def group_detail(gid: str, user=Depends(current_user)):
    g = await get_group(gid)
    m = await users_by_ids(g["members"])
    return {**group_view(g, user["user_id"]), "members": [public_user(m[i]) for i in g["members"] if i in m]}


@api.post("/groups/{gid}/join")
async def join_group(gid: str, user=Depends(current_user)):
    g = await get_group(gid)
    if await add_members(g, user["user_id"]):
        await db.group_invites.update_many({"group_id": gid, "to_id": user["user_id"], "status": "pending"}, {"$set": {"status": "accepted"}})
        await group_post(gid, "system", f"{user['name']} joined the group")
    return group_view(await get_group(gid), user["user_id"])


@api.post("/groups/{gid}/leave")
async def leave_group(gid: str, user=Depends(current_user)):
    g = await member_group(gid, user)
    if g["owner_id"] == user["user_id"]:
        raise HTTPException(400, "Owner cannot leave the group")
    await db.groups.update_one({"group_id": gid}, {"$pull": {"members": user["user_id"]}})
    await group_post(gid, "system", f"{user['name']} left the group")
    return {"ok": True}


@api.post("/groups/{gid}/kick/{uid}")
async def kick_group(gid: str, uid: str, user=Depends(current_user)):
    g = await get_group(gid)
    if g["owner_id"] != user["user_id"] or uid == user["user_id"]:
        raise HTTPException(403, "Only the group owner can remove members")
    if uid not in g["members"]:
        raise HTTPException(404, "User is not a member")
    await db.groups.update_one({"group_id": gid}, {"$pull": {"members": uid}})
    kicked = await db.users.find_one({"user_id": uid}, {"_id": 0, "name": 1})
    await group_post(gid, "system", f"{(kicked or {}).get('name', 'A member')} was removed from the group")
    return {"ok": True}


@api.post("/groups/{gid}/media")
async def group_media(gid: str, kind: str = Form(...), file: UploadFile = File(...), user=Depends(current_user)):
    await member_group(gid, user)
    if user.get("muted"):
        raise HTTPException(403, "You are muted")
    if kind not in ("image", "audio"):
        raise HTTPException(400, "Invalid media")
    url = await save_upload(file, "group", user["user_id"], f"{kind}/")
    await group_post(gid, "media", "📷 Photo" if kind == "image" else "🎤 Voice message", user, {"media_url": url, "media_type": kind})
    return {"ok": True}


@api.get("/group-inbox")
async def group_inbox(user=Depends(current_user)):
    uid = user["user_id"]
    docs = await db.groups.find({"members": uid}, {"_id": 0}).sort("last_ts", -1).to_list(100)
    out = []
    for g in docs:
        seen = (g.get("reads") or {}).get(uid, 0)
        unread = await db.group_msgs.count_documents({"group_id": g["group_id"], "ts": {"$gt": seen}, "user.user_id": {"$ne": uid}, "type": {"$ne": "system"}})
        out.append({**group_view(g, uid), "unread": unread})
    return out


@api.post("/groups/{gid}/invite")
async def invite_group(gid: str, body: GroupInviteIn, user=Depends(current_user)):
    g = await member_group(gid, user)
    ids = [str(i) for i in dict.fromkeys(body.user_ids) if str(i) not in g["members"]]
    if len(g["members"]) + len(ids) > GROUP_MAX:
        raise HTTPException(400, f"Group can have at most {GROUP_MAX} members")
    valid = await users_by_ids(ids)
    sent = 0
    for uid in ids:
        if uid not in valid or await db.group_invites.find_one({"group_id": gid, "to_id": uid, "status": "pending"}):
            continue
        await db.group_invites.insert_one({"id": uuid.uuid4().hex, "group_id": gid, "from_id": user["user_id"], "to_id": uid, "status": "pending", "ts": now_ts()})
        await notify_user(uid, "group_invite", f"invited you to join group {g['name']}", user, gid)
        sent += 1
    return {"ok": True, "sent": sent}


@api.get("/group-invites")
async def my_group_invites(user=Depends(current_user)):
    inv = await db.group_invites.find({"to_id": user["user_id"], "status": "pending"}, {"_id": 0}).sort("ts", -1).to_list(100)
    groups = {g["group_id"]: g for g in await db.groups.find({"group_id": {"$in": [i["group_id"] for i in inv]}}, {"_id": 0}).to_list(100)}
    m = await users_by_ids([i["from_id"] for i in inv])
    return [{"id": i["id"], "ts": i["ts"], "from": public_user(m.get(i["from_id"])), "group": group_view(groups[i["group_id"]], user["user_id"])} for i in inv if i["group_id"] in groups]


@api.post("/group-invites/{iid}/{action}")
async def answer_group_invite(iid: str, action: str, user=Depends(current_user)):
    if action not in ("accept", "decline"):
        raise HTTPException(400, "Invalid action")
    inv = await db.group_invites.find_one_and_update({"id": iid, "to_id": user["user_id"], "status": "pending"}, {"$set": {"status": action + "ed"}})
    if not inv:
        raise HTTPException(404, "Invite not found")
    if action == "accept":
        g = await get_group(inv["group_id"])
        if await add_members(g, user["user_id"]):
            await group_post(g["group_id"], "system", f"{user['name']} joined the group")
    return {"ok": True, "group_id": inv["group_id"]}


async def refund_red(r: dict):
    if r.get("refunded") or not r.get("shares") or r["ts"] + RED_TTL > now_ts():
        return
    done = await db.red_packets.find_one_and_update({"red_id": r["red_id"], "refunded": {"$ne": True}}, {"$set": {"refunded": True}}, return_document=True)
    if done and done.get("shares") and not done.get("free"):
        left = sum(done["shares"])
        await db.users.update_one({"user_id": done["sender_id"]}, {"$inc": {"coins": left}})
        await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": done["sender_id"], "kind": "red_refund", "coins": left, "note": "Unopened red packet returned", "ts": now_ts()})
        await notify_user(done["sender_id"], "wallet", f"The Red Packet you sent wasn't fully claimed. {left:,} coins have been returned to your account")


def red_view(r: dict, uid: str) -> dict:
    mine = next((c for c in r.get("claims", []) if c["user"]["user_id"] == uid), None)
    expired = r["ts"] + RED_TTL <= now_ts()
    return {"red_id": r["red_id"], "group_id": r["group_id"], "sender": r["sender"], "total": r["total"], "qty": r["qty"], "mode": r["mode"], "wish": r["wish"],
            "ts": r["ts"], "opened": len(r.get("claims", [])), "claimed_total": sum(c["amount"] for c in r.get("claims", [])), "claims": r.get("claims", []),
            "my_amount": mine["amount"] if mine else None, "finished": not r.get("shares"), "expired": expired}


def split_red(total: int, qty: int, mode: str) -> list:
    if mode == "identical":
        base = total // qty
        return [base + (1 if i < total - base * qty else 0) for i in range(qty)]
    cuts = sorted(random.sample(range(1, total), qty - 1)) if qty > 1 else []
    parts = [b - a for a, b in zip([0] + cuts, cuts + [total])]
    random.shuffle(parts)
    return parts


@api.get("/groups/{gid}/messages")
async def group_messages(gid: str, user=Depends(current_user)):
    await member_group(gid, user)
    await db.groups.update_one({"group_id": gid}, {"$set": {f"reads.{user['user_id']}": now_ts()}})
    msgs = await db.group_msgs.find({"group_id": gid}, {"_id": 0}).sort("ts", -1).to_list(150)
    msgs.reverse()
    reds = {r["red_id"]: r for r in await db.red_packets.find({"red_id": {"$in": [m["red_id"] for m in msgs if m.get("red_id")]}}, {"_id": 0}).to_list(200)}
    for r in reds.values():
        await refund_red(r)
    for m in msgs:
        if m.get("red_id") in reds:
            r = reds[m["red_id"]]
            m["red"] = {"my_amount": red_view(r, user["user_id"])["my_amount"], "finished": not r.get("shares"), "expired": r["ts"] + RED_TTL <= now_ts(), "wish": r["wish"]}
    return msgs


@api.post("/groups/{gid}/messages")
async def send_group_message(gid: str, body: GroupMsgIn, user=Depends(current_user)):
    await abuse_guard(user, body.text)
    await member_group(gid, user)
    if user.get("muted"):
        raise HTTPException(403, "You are muted")
    await group_post(gid, "text", body.text.strip(), user)
    ai_recheck(body.text, "group_msgs", {"group_id": gid, "text": body.text.strip(), "user.user_id": user["user_id"], "ts": {"$gt": now_ts() - 60}}, None, user["user_id"])
    return {"ok": True}


@api.post("/groups/{gid}/red")
async def send_red(gid: str, body: RedIn, user=Depends(current_user)):
    await member_group(gid, user)
    mode = "identical" if body.mode == "identical" else "lucky"
    if body.total < body.qty:
        raise HTTPException(400, "Total coins must be at least the quantity")
    free = user["role"] == "owner"
    if not free:
        res = await db.users.update_one({"user_id": user["user_id"], "coins": {"$gte": body.total}}, {"$inc": {"coins": -body.total}})
        if not res.modified_count:
            raise HTTPException(400, "Not enough coins")
        await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": user["user_id"], "kind": "red_send", "coins": -body.total, "note": "Sent red packet", "ts": now_ts()})
    r = {"red_id": uuid.uuid4().hex, "group_id": gid, "sender_id": user["user_id"], "sender": public_user(user), "total": body.total, "qty": body.qty,
         "mode": mode, "wish": body.wish.strip() or "Best wishes", "shares": split_red(body.total, body.qty, mode), "claimed_ids": [], "claims": [], "ts": now_ts(), "free": free}
    await db.red_packets.insert_one(r)
    await group_post(gid, "red", r["wish"], user, {"red_id": r["red_id"]})
    return red_view(r, user["user_id"])


@api.get("/red/{rid}")
async def red_detail(rid: str, user=Depends(current_user)):
    r = await db.red_packets.find_one({"red_id": rid}, {"_id": 0})
    if not r:
        raise HTTPException(404, "Red packet not found")
    await member_group(r["group_id"], user)
    await refund_red(r)
    return red_view(r, user["user_id"])


@api.post("/red/{rid}/open")
async def open_red(rid: str, user=Depends(current_user)):
    r = await db.red_packets.find_one({"red_id": rid}, {"_id": 0})
    if not r:
        raise HTTPException(404, "Red packet not found")
    await member_group(r["group_id"], user)
    uid = user["user_id"]
    if r["ts"] + RED_TTL <= now_ts():
        await refund_red(r)
        raise HTTPException(400, "This red packet has expired")
    before = await db.red_packets.find_one_and_update({"red_id": rid, "claimed_ids": {"$ne": uid}, "shares.0": {"$exists": True}, "refunded": {"$ne": True}},
                                                      {"$pop": {"shares": -1}, "$push": {"claimed_ids": uid}})
    if before:
        amount = before["shares"][0]
        await db.red_packets.update_one({"red_id": rid}, {"$push": {"claims": {"user": public_user(user), "amount": amount, "ts": now_ts()}}})
        await db.users.update_one({"user_id": uid}, {"$inc": {"diamonds": amount}})
        await db.wallet_logs.insert_one({"id": uuid.uuid4().hex, "user_id": uid, "kind": "red_open", "diamonds": amount, "note": f"Red packet from {r['sender']['name']}", "ts": now_ts()})
    r = await db.red_packets.find_one({"red_id": rid}, {"_id": 0})
    return red_view(r, uid)



@app.on_event("shutdown")
async def shutdown():
    client.close()


app.include_router(api)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ['CORS_ORIGINS'].split(','),
    allow_methods=["*"],
    allow_headers=["*"],
)
