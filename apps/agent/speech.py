"""Georgian speech via Azure AI Speech (ka-GE). The browser records and encodes 16 kHz mono 16-bit WAV;
the server never uses its own microphone."""
from __future__ import annotations

import hashlib
import os
import tempfile
from functools import lru_cache

from packages.contracts.config import env

VOICE = env("AZURE_TTS_VOICE", "ka-GE-EkaNeural")


def available() -> bool:
    return bool(env("AZURE_SPEECH_KEY") and env("AZURE_SPEECH_REGION"))


def _config():
    import azure.cognitiveservices.speech as sdk

    cfg = sdk.SpeechConfig(subscription=env("AZURE_SPEECH_KEY"), region=env("AZURE_SPEECH_REGION"))
    return sdk, cfg


def transcribe(wav: bytes) -> dict:
    if not available():
        return {"ok": False, "error": "voice_unavailable"}
    if len(wav) < 2000:
        return {"ok": False, "error": "too_short"}
    sdk, cfg = _config()
    cfg.speech_recognition_language = "ka-GE"
    fd, path = tempfile.mkstemp(suffix=".wav")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(wav)
        rec = sdk.SpeechRecognizer(speech_config=cfg, audio_config=sdk.audio.AudioConfig(filename=path))
        r = rec.recognize_once()
        del rec
        if r.reason == sdk.ResultReason.RecognizedSpeech and r.text.strip():
            return {"ok": True, "text": r.text.strip()}
        if r.reason == sdk.ResultReason.NoMatch:
            return {"ok": False, "error": "no_match"}
        det = getattr(r, "cancellation_details", None)
        return {"ok": False, "error": f"canceled: {getattr(det, 'error_details', '')}"[:200]}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


@lru_cache(maxsize=256)
def _tts_cached(digest: str, text: str) -> bytes | None:
    sdk, cfg = _config()
    cfg.speech_synthesis_voice_name = VOICE
    cfg.set_speech_synthesis_output_format(sdk.SpeechSynthesisOutputFormat.Audio24Khz48KBitRateMonoMp3)
    syn = sdk.SpeechSynthesizer(speech_config=cfg, audio_config=None)
    r = syn.speak_text_async(text).get()
    if r.reason == sdk.ResultReason.SynthesizingAudioCompleted:
        return bytes(r.audio_data)
    return None


def synthesize(text: str) -> bytes | None:
    if not available() or not text.strip():
        return None
    text = text[:600]
    return _tts_cached(hashlib.sha256(text.encode()).hexdigest(), text)
