"""KAN-539: only a real 429/503 may put a provider on cooldown (offline)."""

import httpx
import openai
import pytest

from app.core.services.model_fallback import (
    PROVIDER_COOLDOWN_SECONDS,
    ModelFallbackManager,
)
from tests.test_script_ladder_429_cooldown import FakeRedis


async def _run(failure):
    """Fail the first provider with an exception or a returned error result."""
    redis = FakeRedis()
    expiries = []
    original_set = redis.set

    async def recording_set(key, value, expire=3600):
        expiries.append(expire)
        return await original_set(key, value, expire)

    redis.set = recording_set

    async def no_sleep(_seconds):
        return None

    async def generate(model_id):
        if not model_id.startswith("ollama/"):
            return {"status": "success"}
        if isinstance(failure, Exception):
            raise failure
        return {"status": "error", "error": failure}

    manager = ModelFallbackManager(redis_service=redis, sleep=no_sleep)
    result = await manager.try_model_list_with_fallback(
        ["ollama/first", "zai/second"], generate, {}
    )
    assert result["status"] == "success"
    return manager.cooldown_key("ollama") in redis.values, expiries


def _with_status(message, status):
    error = RuntimeError(message)
    error.status_code = status
    return error


def _sdk_error(status, message):
    response = httpx.Response(status, request=httpx.Request("POST", "http://test"))
    error_class = {
        400: openai.BadRequestError,
        429: openai.RateLimitError,
        503: openai.InternalServerError,
    }[status]
    return error_class(message, response=response, body=None)


UNRELATED = [
    "prompt has 5031 tokens",
    "bad request id 84291",
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [RuntimeError(text) for text in UNRELATED]
    + [_with_status(text, 400) for text in UNRELATED]
    + [_sdk_error(400, text) for text in UNRELATED]
    + UNRELATED
    + [f"HTTP 400: {text}" for text in UNRELATED]
    + [
        _with_status("HTTP 429: quoted in a bad request", 400),
        _with_status("rate limit", 400),
        RuntimeError("invalid rate limit parameter"),
        RuntimeError("Rate limit must be a positive integer"),
        RuntimeError("field 'too many requests' is not allowed"),
        RuntimeError("model says service unavailable in its prompt"),
        "Image generation failed: prompt mentions HTTP 503: somewhere",
        "HTTP 4290: not a status",
    ],
    ids=repr,
)
async def test_unrelated_errors_start_no_cooldown(failure):
    cooled, _ = await _run(failure)
    assert not cooled


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        _with_status("boom", 429),
        _with_status("boom", 503),
        _sdk_error(429, "boom"),
        _sdk_error(503, "boom"),
        # ModelsLab image adapter, raised
        Exception('HTTP 429: {"message": "slow down"}'),
        Exception("HTTP 503: <html>upstream</html>"),
        # returned error results, wrapped by the fallback manager
        "HTTP 429: slow down",
        "HTTP 503: down",
        "Image generation failed: Rate limit exceeded",
        "Too Many Requests",
        "429 Too Many Requests",
        "Service Unavailable",
    ],
    ids=repr,
)
async def test_real_429_and_503_start_60_minute_cooldown(failure):
    cooled, expiries = await _run(failure)
    assert cooled
    assert expiries == [PROVIDER_COOLDOWN_SECONDS] == [3600]


# Wrappers used by the ModelsLab image and audio adapters.
WRAPPERS = [
    "Image generation failed: ",
    "Image-to-Image generation failed: ",
    "TTS generation failed: ",
    "sound_effect generation failed: ",
    "music generation failed: ",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapper", WRAPPERS)
@pytest.mark.parametrize(
    "message",
    ["HTTP 429: slow down", "HTTP 503: down", "Rate limit exceeded"],
)
@pytest.mark.parametrize("raised", [True, False], ids=["raised", "returned"])
async def test_wrapped_real_limits_start_cooldown(wrapper, message, raised):
    text = wrapper + message
    cooled, expiries = await _run(Exception(text) if raised else text)
    assert cooled
    assert expiries == [PROVIDER_COOLDOWN_SECONDS]


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapper", WRAPPERS)
@pytest.mark.parametrize(
    "message", UNRELATED + [f"HTTP 400: {text}" for text in UNRELATED]
)
@pytest.mark.parametrize("raised", [True, False], ids=["raised", "returned"])
async def test_wrapped_unrelated_errors_start_no_cooldown(wrapper, message, raised):
    text = wrapper + message
    cooled, _ = await _run(Exception(text) if raised else text)
    assert not cooled
