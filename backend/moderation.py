import asyncio
import base64
import io
import json
import logging
import os
import re
import uuid

from emergentintegrations.llm.chat import ImageContent, LlmChat, UserMessage

logger = logging.getLogger("moderation")
MODEL = ("openai", "gpt-5.4-mini")

# common Hindi / Hinglish / English abuses (normalized: lowercase, no spaces/symbols, repeated letters collapsed)
BAD_WORDS = [
    "madarchod", "maderchod", "madarchot", "madrchod", "mc", "bhenchod", "behenchod", "bahenchod", "behanchod", "bhanchod", "bc", "benchod",
    "bhosdike", "bhosdi", "bhosda", "bsdk", "bhosadike", "chutiya", "chutiye", "chutia", "chut", "choot", "lund", "lauda", "lavda", "loda", "lodu",
    "randi", "rendi", "randwa", "gandu", "gaand", "harami", "haramkhor", "kamina", "kamine", "jhaat", "jhant", "tatte",
    "chodu", "chudai", "chudi", "gaandmara", "bhadwa", "bhadwe", "betichod", "chinal",
    "fuck", "fucker", "fucking", "motherfucker", "mf", "bitch", "slut", "whore", "dick", "pussy", "asshole", "bastard", "cunt", "nude",
]
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})
_TOKEN = re.compile(r"^\[\[(e3d|img|room|sheep|song|cover|gif):")
_CACHE: dict = {}


def _norm(s: str) -> str:
    s = s.lower().translate(_LEET)
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[^a-z\u0900-\u097f ]", "", s))


_NORMED = [(_norm(w), len(_norm(w)) < 6) for w in BAD_WORDS]


def local_abuse(text: str) -> bool:
    n = _norm(text)
    words = set(n.split())
    joined = n.replace(" ", "")
    for w, short in _NORMED:
        if (w in words) if short else (w in joined):
            return True
    return bool(re.search(r"(मादरचोद|बहनचोद|भोसड|चूतिय|रंडी|गांडू|लौड़|लंड)", text))


def _chat(system: str) -> LlmChat:
    return LlmChat(api_key=os.environ.get("EMERGENT_LLM_KEY"), session_id=f"mod-{uuid.uuid4().hex}", system_message=system).with_model(*MODEL)


def _yes(reply: str) -> bool:
    try:
        return bool(json.loads(re.search(r"\{.*\}", reply, re.S).group(0)).get("block"))
    except Exception:
        return "true" in (reply or "").lower()


TEXT_SYS = ("You moderate chat in an Indian social voice app. Reply ONLY JSON {\"block\": true|false}. "
            "block=true if the message contains abusive slurs, sexual/vulgar words or sexual harassment in any language or spelling "
            "(Hindi, Hinglish, English, Bengali, Punjabi etc., including disguised spellings). Normal talk, jokes, mild words like 'pagal' are false.")
IMG_SYS = ("You moderate images for a social app. Reply ONLY JSON {\"block\": true|false}. "
           "block=true if the image shows nudity, sexual acts, exposed genitals/breasts, sexually suggestive poses in underwear/lingerie, or porn. Otherwise false.")


async def text_blocked(text: str) -> bool:
    t = (text or "").strip()
    if not t or _TOKEN.match(t):
        return False
    if local_abuse(t):
        return True
    if len(re.sub(r"[^a-zA-Z\u0900-\u097f]", "", t)) < 3:
        return False
    key = _norm(t)[:200]
    if key in _CACHE:
        return _CACHE[key]
    try:
        reply = await asyncio.wait_for(_chat(TEXT_SYS).send_message(UserMessage(text=t[:500])), 4)
        res = _yes(reply)
    except Exception as e:
        logger.warning(f"text moderation skipped: {e}")
        return False
    if len(_CACHE) > 5000:
        _CACHE.clear()
    _CACHE[key] = res
    return res


def _thumb(data: bytes) -> str:
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im.seek(0)
    im = im.convert("RGB")
    im.thumbnail((448, 448))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=80)
    return base64.b64encode(out.getvalue()).decode()


async def image_blocked(data: bytes) -> bool:
    try:
        b64 = await asyncio.to_thread(_thumb, data)
    except Exception:
        return False
    try:
        reply = await asyncio.wait_for(_chat(IMG_SYS).send_message(UserMessage(text="Check this image.", file_contents=[ImageContent(image_base64=b64)])), 12)
        return _yes(reply)
    except Exception as e:
        logger.warning(f"image moderation skipped: {e}")
        return False
