"""Georgian speech via OpenAI: speech-to-text (gpt-4o-transcribe) and text-to-speech (gpt-4o-mini-tts).

The browser records (MediaRecorder, webm/opus or mp4) and uploads the clip; the server never uses its own microphone.
The same OPENAI_API_KEY as the agent is used. Models can be overridden in .env.
"""
from __future__ import annotations

import hashlib
from functools import lru_cache

from packages.contracts.config import env
from packages.security.privacy import redact

STT_MODEL = env("OPENAI_STT_MODEL", "gpt-4o-transcribe")
TTS_MODEL = env("OPENAI_TTS_MODEL", "gpt-4o-mini-tts")
TTS_VOICE = env("OPENAI_TTS_VOICE", "coral")
TTS_STYLE = ("Speak Georgian (ქართული) naturally, warmly and a little slowly and clearly, "
             "like a patient helper talking to an elderly person.")
# Domain words help the recognizer with shop and product names.
STT_PROMPT = "ქართული საუბარი ონლაინ შოპინგზე: ჩაიდანი, პარაცეტამოლი, ვიტამინი, ზუმერი, ელიტ ელექტრონიქსი, ჯი პი სი, ლარი."


def available() -> bool:
    return bool(env("OPENAI_API_KEY"))


def _client():
    from openai import OpenAI

    return OpenAI(api_key=env("OPENAI_API_KEY"), timeout=60)


def _ext(content_type: str) -> str:
    ct = (content_type or "").lower()
    for key, ext in (("webm", "webm"), ("ogg", "ogg"), ("mp4", "mp4"), ("mpeg", "mp3"), ("wav", "wav")):
        if key in ct:
            return ext
    return "webm"


def transcribe(audio: bytes, content_type: str = "audio/webm") -> dict:
    if not available():
        return {"ok": False, "error": "voice_unavailable"}
    if len(audio) < 1500:
        return {"ok": False, "error": "too_short"}
    try:
        r = _client().audio.transcriptions.create(
            model=STT_MODEL, file=(f"speech.{_ext(content_type)}", audio, content_type or "audio/webm"),
            language="ka", prompt=STT_PROMPT)
    except Exception as e:  # network or API error: report, never crash the page
        return {"ok": False, "error": f"stt_failed: {type(e).__name__}"}
    text = redact((getattr(r, "text", "") or "").strip())[0]
    return {"ok": True, "text": text} if text else {"ok": False, "error": "no_match"}


@lru_cache(maxsize=256)
def _tts_cached(digest: str, text: str) -> bytes | None:
    try:
        r = _client().audio.speech.create(model=TTS_MODEL, voice=TTS_VOICE, input=text,
                                          instructions=TTS_STYLE, response_format="mp3")
        return r.content
    except Exception:
        return None


def synthesize(text: str) -> bytes | None:
    if not available() or not text.strip():
        return None
    text = redact(text[:600])[0]
    return _tts_cached(hashlib.sha256(text.encode()).hexdigest(), text)
