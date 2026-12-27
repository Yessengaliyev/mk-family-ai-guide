"""Голосовые сообщения: ElevenLabs Scribe понимает русский, казахский и их смесь."""
import logging
import os

import httpx

log = logging.getLogger("voice")
URL = "https://api.elevenlabs.io/v1/speech-to-text"


def enabled() -> bool:
    return bool(os.getenv("ELEVENLABS_API_KEY"))


async def transcribe(audio: bytes, mime: str = "audio/ogg") -> str | None:
    if not enabled() or not audio:
        return None
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(URL, headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]},
                             data={"model_id": "scribe_v2", "tag_audio_events": "false"},
                             files={"file": ("voice", audio, mime)})
        r.raise_for_status()
        return r.json().get("text", "").strip() or None
    except (httpx.HTTPError, ValueError) as e:
        log.warning("не распознал голос: %s", type(e).__name__)
        return None
