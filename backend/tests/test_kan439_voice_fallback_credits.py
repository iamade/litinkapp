"""KAN-439 (AAA finding c21424): an unusable voice must fail clearly, and a
failed audio run must not take credits.

Before this change the ElevenLabs voice ID was passed to backup providers
unchanged, the backup produced a different voice, and that counted as success;
the user saw "All models failed. Last error: 'piapi'" only when everything
errored. These tests pin the two behaviours the AAA test called out.
"""

import os
import uuid

os.environ.setdefault("ENVIRONMENT", "staging")
os.environ.setdefault("JWT_SECRET_KEY", "x" * 48)
os.environ.setdefault("OPENAI_API_KEY", "sk-dummy")
os.environ.setdefault("MODELSLAB_API_KEY", "dummy")
os.environ.setdefault("MAIL_FROM", "noreply@example.com")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_dummy")
os.environ.setdefault("STRIPE_PUBLISHABLE_KEY", "pk_test_dummy")
for _k in ["SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "REDIS_URL", "CELERY_BROKER_URL"]:
    os.environ.setdefault(_k, "dummy" if "PORT" not in _k else "0")

import pytest

from app.core.services.piapi_audio_adapter import PiAPIAudioAdapter

ELEVENLABS_VOICE = "21m00Tcm4TlvDq8ikWAM"   # 20 chars, alphanumeric


class _Router:
    """Minimal router: a ladder and a model splitter."""

    def __init__(self, ladder):
        self._ladder = ladder

    def resolve(self, tier=None, media_type=None):
        return list(self._ladder)

    def split_model(self, model):
        provider, _, provider_model = model.partition("/")
        return provider, provider_model


class _Storage:
    async def persist_from_url(self, url, path, content_type=None):
        return "https://cdn.example.test/" + path

    @staticmethod
    def build_media_path(*args, **kwargs):
        return "audio/" + uuid.uuid4().hex + ".mp3"


def _adapter(ladder, calls):
    adapter = PiAPIAudioAdapter(router=_Router(ladder), storage_service=_Storage())

    async def elevenlabs_tts(**kwargs):
        calls.append(("elevenlabs", kwargs.get("voice_id")))
        return {"status": "error", "error": "elevenlabs voice not found"}

    async def piapi_tts(**kwargs):
        calls.append(("piapi", kwargs.get("voice_id")))
        return {"status": "success", "audio_url": "https://p.example.test/a.mp3", "metadata": {}}

    adapter._generate_elevenlabs_tts = elevenlabs_tts
    adapter._generate_piapi_tts = piapi_tts
    return adapter


@pytest.mark.asyncio
async def test_backup_provider_is_not_asked_to_use_an_elevenlabs_voice():
    calls = []
    adapter = _adapter(["elevenlabs/eleven_multilingual_v2", "piapi/f5-tts"], calls)

    # The router must offer both rungs for the adapter to consider them.
    adapter.tts_router = type("R", (), {"synthesize": None})()
    result = await adapter._try_ladder(
        operation="tts",
        ladder=["elevenlabs/eleven_multilingual_v2", "piapi/f5-tts"],
        call_by_provider={
            "elevenlabs": lambda model: adapter._generate_elevenlabs_tts(voice_id=ELEVENLABS_VOICE),
            "piapi": lambda model: adapter._generate_piapi_tts(voice_id=ELEVENLABS_VOICE),
        },
        voice_id=ELEVENLABS_VOICE,
    )

    # piapi must never receive the ElevenLabs voice, so no silent voice swap
    assert [c for c in calls if c[0] == "piapi"] == []
    assert result["status"] == "error"
    assert result["error_code"] == "VOICE_UNAVAILABLE"
    assert ELEVENLABS_VOICE in result["error"]
    assert "not available" in result["error"]
    # the raw provider tail is kept for logs, not as the only message
    assert "voice_not_supported" in result["error"]
    assert "no credits were charged" in result["error"]


@pytest.mark.asyncio
async def test_non_elevenlabs_voice_still_falls_back():
    calls = []
    adapter = _adapter(["elevenlabs/eleven_multilingual_v2", "piapi/f5-tts"], calls)

    result = await adapter._try_ladder(
        operation="tts",
        ladder=["elevenlabs/eleven_multilingual_v2", "piapi/f5-tts"],
        call_by_provider={
            "elevenlabs": lambda model: adapter._generate_elevenlabs_tts(voice_id="short-voice"),
            "piapi": lambda model: adapter._generate_piapi_tts(voice_id="short-voice"),
        },
        voice_id="short-voice",
    )
    assert result["status"] == "success"
    assert [c[0] for c in calls] == ["elevenlabs", "piapi"]


@pytest.mark.asyncio
async def test_elevenlabs_voice_still_works_on_elevenlabs():
    calls = []
    adapter = _adapter(["elevenlabs/eleven_multilingual_v2"], calls)

    async def ok_elevenlabs(**kwargs):
        calls.append(("elevenlabs", kwargs.get("voice_id")))
        return {"status": "success", "audio_url": "https://p.example.test/a.mp3", "metadata": {}}

    adapter._generate_elevenlabs_tts = ok_elevenlabs
    result = await adapter._try_ladder(
        operation="tts",
        ladder=["elevenlabs/eleven_multilingual_v2"],
        call_by_provider={
            "elevenlabs": lambda model: adapter._generate_elevenlabs_tts(voice_id=ELEVENLABS_VOICE)
        },
        voice_id=ELEVENLABS_VOICE,
    )
    assert result["status"] == "success"
    assert result["metadata"]["provider"] == "elevenlabs"


def test_voice_detection_helper():
    assert PiAPIAudioAdapter._looks_like_elevenlabs_voice(ELEVENLABS_VOICE) is True
    assert PiAPIAudioAdapter._looks_like_elevenlabs_voice("narrator") is False
    assert PiAPIAudioAdapter._looks_like_elevenlabs_voice(None) is False
    assert PiAPIAudioAdapter._looks_like_elevenlabs_voice("21m00Tcm4TlvDq8ikWA") is False
