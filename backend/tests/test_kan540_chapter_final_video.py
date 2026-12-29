"""KAN-540: the Video tab must be able to learn a chapter's final-video state.

getVideoProduction in the frontend was a stub, so the Rendered Video block (and
its Download button) could never render. This endpoint gives the panel the
generation's merge state, the merge record id the server download route needs
(KAN-140) and the per-scene lip-sync warnings, without exposing any clean or
direct storage link.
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

from app.api.routes.ai import routes as ai_routes


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None


class _Session:
    """Returns queued results: generations first, then the merge record."""

    def __init__(self, generations, merges):
        self._queue = [_Result(generations), _Result(merges)]

    async def exec(self, statement):
        return self._queue.pop(0)


class _Gen:
    def __init__(self, final_video_url=None, merge_id=None, status="completed", clips=True, warnings=None):
        self.id = uuid.uuid4()
        self.user_id = uuid.uuid4()
        self.chapter_id = "chapter-1"
        self.task_meta = {}
        self.generation_status = status
        self.error_message = None
        self.video_data = {"scene_videos": [{"scene_id": "scene_1", "video_url": "u"}]} if clips else {}
        self.merge_data = {}
        if final_video_url:
            self.merge_data["final_video_url"] = final_video_url
        if merge_id:
            self.merge_data["merge_operation_id"] = merge_id
        if warnings:
            self.merge_data["lipsync_warnings"] = warnings


class _Merge:
    def __init__(self, status):
        self.id = uuid.uuid4()
        self.merge_status = status


class _User:
    id = uuid.uuid4()


@pytest.mark.asyncio
async def test_no_generation_reports_cannot_create():
    session = _Session([], [])
    out = await ai_routes.get_chapter_final_video("chapter-1", None, session, _User())
    assert out["has_generation"] is False
    assert out["can_create"] is False
    assert out["final_video_url"] is None


@pytest.mark.asyncio
async def test_raw_first_clip_is_not_a_finished_video():
    """KAN-545: video_url alone may still be the first raw scene clip."""
    gen = _Gen(final_video_url=None, status="video_completed")
    gen.video_url = "https://cdn/scene_1_raw.mp4"
    session = _Session([gen], [])
    out = await ai_routes.get_chapter_final_video("chapter-1", "script-1", session, _User())
    assert out["has_generation"] is True
    assert out["is_completed"] is False
    assert out["can_create"] is True
    assert out["final_video_url"] is None


@pytest.mark.asyncio
async def test_completed_merge_returns_record_for_download_route():
    merge = _Merge("COMPLETED")
    gen = _Gen(final_video_url="https://cdn/final.mp4", status="completed", warnings=["scene_2"])
    session = _Session([gen], [merge])
    out = await ai_routes.get_chapter_final_video("chapter-1", None, session, _User())

    assert out["is_completed"] is True
    assert out["final_video_url"] == "https://cdn/final.mp4"
    # the download route needs the merge record id
    assert out["merge_operation_id"] == str(merge.id)
    assert out["merge_operation_status"] == "COMPLETED"
    assert out["lipsync_warnings"] == ["scene_2"]
    # no clean master and no direct storage link in this payload
    assert "clean_video_url" not in out


@pytest.mark.asyncio
async def test_failed_merge_exposes_error_and_is_not_completed():
    gen = _Gen(final_video_url=None, status="failed")
    gen.error_message = "Missing scripted speech, merge aborted: scene_2 (1/2 lines missing)"
    session = _Session([gen], [_Merge("FAILED")])
    out = await ai_routes.get_chapter_final_video("chapter-1", None, session, _User())
    assert out["is_completed"] is False
    assert "scene_2" in out["error_message"]
    assert out["merge_operation_status"] == "FAILED"
