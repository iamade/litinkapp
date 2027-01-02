"""KAN-544: a clip made without its audio must be recorded, not reported as lip-synced.

Offline: provider, ffmpeg, storage, download and database are faked.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.services import ffmpeg_utils, modelslab_v7_video, storage
from app.core.services.modelslab_v7_video import ModelsLabV7VideoService
from app.tasks import video_tasks

AUDIO_URL = "https://media.example.com/audio/line.mp3"
MODEL = "wan2.6-i2v"
OK = {"status": "success", "output": ["https://cdn.example.com/v.mp4"]}
DURATION_ERROR = {
    "status": "error",
    "error": "Audio duration invalid at /srv/secret/path.mp3",
}


class _Response:
    status = 200

    def __init__(self, body):
        self.body = body

    async def json(self):
        return dict(self.body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _fake_provider(monkeypatch, bodies):
    """Replace HTTP with queued provider replies; return the sent payloads."""
    sent = []
    queue = list(bodies)

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def post(self, url, json=None, **kwargs):
            sent.append(dict(json))
            return _Response(queue.pop(0))

    monkeypatch.setattr(modelslab_v7_video.aiohttp, "ClientSession", _Session)
    return sent


async def _run(
    monkeypatch,
    *,
    duration,
    bodies=(OK,),
    padded=None,
    probed=None,
    pad_error=None,
    audio_extra=None,
):
    sent = _fake_provider(monkeypatch, bodies)
    monkeypatch.setattr(
        video_tasks,
        "pad_audio_to_min_duration",
        AsyncMock(return_value=padded, side_effect=pad_error),
    )
    monkeypatch.setattr(
        ffmpeg_utils,
        "probe_audio_duration_from_url",
        AsyncMock(return_value=probed),
    )
    store = MagicMock()
    store.persist_from_url = AsyncMock(
        return_value="https://media.example.com/video/v.mp4"
    )
    monkeypatch.setattr(storage, "get_storage_service", lambda: store)
    monkeypatch.setattr(
        video_tasks, "rehydrate_media_provider_metadata", AsyncMock()
    )
    monkeypatch.setattr(
        video_tasks, "_persist_provider_attempt_diagnostic", AsyncMock()
    )

    results = await video_tasks.generate_scene_videos(
        ModelsLabV7VideoService(),
        "00000000-0000-0000-0000-000000000001",
        ["A scene"],
        {
            "characters": [
                {
                    "id": "a1",
                    "scene_number": 1,
                    "audio_url": AUDIO_URL,
                    "duration": duration,
                    **(audio_extra or {}),
                }
            ]
        },
        {"scene_images": [{"image_url": "https://media.example.com/i.png"}]},
        "realistic",
        session=AsyncMock(execute=AsyncMock(return_value=MagicMock())),
    )
    assert results[0] is not None
    return results[0], sent


def _assert_dropped(clip, reason):
    assert clip["has_lipsync"] is False
    assert clip["audio_dropped"]["reason"] == reason
    message = clip["audio_dropped"]["message"]
    for leak in ("/", "http", "secret", "Exception"):
        assert leak not in message


@pytest.mark.asyncio
async def test_too_long(monkeypatch):
    clip, sent = await _run(monkeypatch, duration=10_000)
    assert "init_audio" not in sent[0]
    _assert_dropped(clip, "audio_too_long")


@pytest.mark.asyncio
async def test_unreadable(monkeypatch):
    clip, sent = await _run(monkeypatch, duration=0, probed=None)
    assert "init_audio" not in sent[0]
    _assert_dropped(clip, "audio_unreadable")


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [None, RuntimeError("/tmp/secret.mp3 broke")])
async def test_cannot_be_padded(monkeypatch, error):
    clip, sent = await _run(monkeypatch, duration=0.2, pad_error=error)
    assert "init_audio" not in sent[0]
    _assert_dropped(clip, "audio_pad_failed")


@pytest.mark.asyncio
async def test_provider_retry_without_audio(monkeypatch):
    clip, sent = await _run(monkeypatch, duration=4, bodies=(DURATION_ERROR, OK))
    assert "init_audio" in sent[0]
    assert "init_audio" not in sent[1]
    _assert_dropped(clip, "provider_rejected_audio")


@pytest.mark.asyncio
async def test_fallback_model_that_keeps_audio_is_not_flagged(monkeypatch):
    # Primary rejects the audio and is then unavailable; fallback keeps audio.
    unavailable = {
        "status": "error",
        "message": "Video cannot be generated at the moment, try use another model",
    }
    clip, sent = await _run(
        monkeypatch, duration=4, bodies=(DURATION_ERROR, unavailable, OK)
    )
    assert "init_audio" in sent[-1]
    assert clip["has_lipsync"] is True
    assert clip["audio_dropped"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("duration,padded", [(4, None), (0.2, AUDIO_URL)])
async def test_good_audio_has_no_warning(monkeypatch, duration, padded):
    clip, sent = await _run(monkeypatch, duration=duration, padded=padded)
    assert sent[0]["init_audio"]
    assert clip["has_lipsync"] is True
    assert clip.get("audio_dropped") is None


CDN_AUDIO_URL = "https://cdn.example.com/audio/original.mp3"
PADDED_URL = "https://media.example.com/audio/padded.mp3"
UNAVAILABLE = {
    "status": "error",
    "message": "Video cannot be generated at the moment, try use another model",
}


def _fresh_cdn():
    return {
        "provider_audio_url": CDN_AUDIO_URL,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "duration,pad_error,reason",
    [
        (10_000, None, "audio_too_long"),
        (0, None, "audio_unreadable"),
        (0.2, None, "audio_pad_failed"),
        (0.2, RuntimeError("broke"), "audio_pad_failed"),
    ],
)
async def test_dropped_audio_ignores_fresh_cdn_link(
    monkeypatch, duration, pad_error, reason
):
    # Primary model is unavailable, so the fallback model is exercised too.
    clip, sent = await _run(
        monkeypatch,
        duration=duration,
        pad_error=pad_error,
        bodies=(UNAVAILABLE, OK),
        audio_extra=_fresh_cdn(),
    )
    assert len(sent) == 2
    assert all("init_audio" not in payload for payload in sent)
    _assert_dropped(clip, reason)


@pytest.mark.asyncio
async def test_padded_audio_replaces_fresh_cdn_link(monkeypatch):
    clip, sent = await _run(
        monkeypatch,
        duration=0.2,
        padded=PADDED_URL,
        bodies=(UNAVAILABLE, OK),
        audio_extra=_fresh_cdn(),
    )
    assert [payload.get("init_audio") for payload in sent] == [PADDED_URL] * 2
    assert clip["has_lipsync"] is True
    assert clip["audio_dropped"] is None


@pytest.mark.asyncio
async def test_untouched_audio_uses_fresh_cdn_link(monkeypatch):
    clip, sent = await _run(monkeypatch, duration=4, audio_extra=_fresh_cdn())
    assert sent[0]["init_audio"] == CDN_AUDIO_URL
    assert clip["has_lipsync"] is True
