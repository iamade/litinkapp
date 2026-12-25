"""KAN-538: a daily download is counted only once the file has been fetched.

Offline: SQLite file database and a fake storage service. The PostgreSQL
advisory lock is emulated (see PgLockSession); it is not run against a server.
"""

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.routes.merge import routes
from app.api.services.subscription import SubscriptionManager
from app.merges.models import MergeOperation
from app.subscriptions.models import SubscriptionTier, UserDownload


class PgLockSession(AsyncSession):
    """Reports a PostgreSQL dialect and emulates pg_advisory_xact_lock.

    The lock is held until commit, rollback or close, as PostgreSQL does.
    """

    locks: dict = {}
    held = None

    def get_bind(self, *args, **kwargs):
        class Bind:
            class dialect:
                name = "postgresql"

        # SQLAlchemy itself also calls get_bind to run statements
        if not args and not kwargs:
            return Bind
        return super().get_bind(*args, **kwargs)

    async def execute(self, statement, params=None, *args, **kwargs):
        if "pg_advisory_xact_lock" in str(statement):
            lock = self.locks.setdefault(params["key"], asyncio.Lock())
            await lock.acquire()
            self.held = lock
            return None
        return await super().execute(statement, params, *args, **kwargs)

    def _release(self):
        if self.held:
            self.held.release()
            self.held = None

    async def commit(self):
        await super().commit()
        self._release()

    async def rollback(self):
        await super().rollback()
        self._release()

    async def close(self):
        await super().close()
        self._release()


class FakeStorage:
    def __init__(self, result=b"video-bytes", error=None, gate=None):
        self.result, self.error, self.gate = result, error, gate
        self.calls = []

    async def download(self, path):
        self.calls.append(path)
        if self.gate:
            await self.gate()
        if self.error:
            raise self.error
        return self.result


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    PgLockSession.locks = {}
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/kan538.db")
    sessions = async_sessionmaker(engine, expire_on_commit=False, class_=PgLockSession)
    tier = AsyncMock(return_value=SubscriptionTier.BASIC)  # 5 downloads a day
    monkeypatch.setattr(SubscriptionManager, "get_user_tier", tier)

    async def setup(url="/static/merges/out.mp4", used=0):
        async with engine.begin() as conn:
            # Untyped columns: the models' PostgreSQL defaults are invalid in SQLite
            for model in (MergeOperation, UserDownload):
                columns = ", ".join(c.name for c in model.__table__.columns)
                await conn.execute(
                    text(f"CREATE TABLE {model.__tablename__} ({columns})")
                )
        user_id, merge_id = uuid.uuid4(), uuid.uuid4()
        async with sessions() as session:
            session.add(
                MergeOperation(
                    id=merge_id,
                    user_id=user_id,
                    merge_status="COMPLETED",
                    output_file_url=url,
                )
            )
            for _ in range(used):
                session.add(UserDownload(user_id=user_id))
            await session.commit()
        return user_id, merge_id

    async def download(user_id, merge_id, storage, **kwargs):
        monkeypatch.setattr(routes, "storage_service", storage)
        async with sessions() as session:
            return await routes.download_merge_result(
                str(merge_id),
                session=session,
                current_user={"id": str(user_id)},
                **{"remove_watermark": False, **kwargs},
            )

    async def count():
        async with sessions() as session:
            return len((await session.exec(select(UserDownload))).all())

    class Env:
        pass

    e = Env()
    e.setup, e.download, e.count, e.tier = setup, download, count, tier
    e.sessions = sessions
    yield e
    # aiosqlite threads keep pytest alive unless the engine is disposed
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url, storage, status",
    [
        (None, FakeStorage(), 404),
        ("", FakeStorage(), 404),
        # The route has always turned "not in storage" into a 500
        ("/static/x.mp4", FakeStorage(result=None), 500),
        ("/static/x.mp4", FakeStorage(result=b""), 500),
        ("/static/x.mp4", FakeStorage(error=RuntimeError("storage down")), 500),
        ("/static/x.mp4", FakeStorage(error=TimeoutError("read cut off")), 500),
    ],
    ids=["no-url", "empty-url", "missing", "empty-file", "error", "read-timeout"],
)
async def test_failed_download_is_not_counted(env, url, storage, status):
    user_id, merge_id = await env.setup(url=url)
    with pytest.raises(HTTPException) as exc:
        await env.download(user_id, merge_id, storage)
    assert exc.value.status_code == status
    assert await env.count() == 0


@pytest.mark.asyncio
async def test_failure_building_response_is_not_counted(env, monkeypatch):
    user_id, merge_id = await env.setup()

    def broken(*args, **kwargs):
        raise RuntimeError("cannot build response")

    monkeypatch.setattr(routes, "StreamingResponse", broken)
    with pytest.raises(HTTPException):
        await env.download(user_id, merge_id, FakeStorage())
    assert await env.count() == 0


@pytest.mark.asyncio
async def test_cancelled_fetch_is_not_counted(env):
    user_id, merge_id = await env.setup()
    with pytest.raises(asyncio.CancelledError):
        await env.download(
            user_id, merge_id, FakeStorage(error=asyncio.CancelledError())
        )
    assert await env.count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tier", [SubscriptionTier.BASIC, SubscriptionTier.PROFESSIONAL]
)
async def test_successful_download_counts_once(env, tier):
    env.tier.return_value = tier
    user_id, merge_id = await env.setup()
    response = await env.download(user_id, merge_id, FakeStorage())
    assert response.headers["content-length"] == str(len(b"video-bytes"))
    assert await env.count() == 1


@pytest.mark.asyncio
async def test_concurrent_requests_cannot_exceed_limit(env):
    user_id, merge_id = await env.setup(used=4)  # one download left
    arrived = []
    both = asyncio.Event()

    async def gate():
        # Both requests pass the first check before either one records
        arrived.append(1)
        if len(arrived) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), 5)

    storage = FakeStorage(gate=gate)
    results = await asyncio.gather(
        env.download(user_id, merge_id, storage),
        env.download(user_id, merge_id, storage),
        return_exceptions=True,
    )
    refused = [r for r in results if isinstance(r, HTTPException)]
    assert [r.status_code for r in refused] == [403]
    assert len(storage.calls) == 2
    assert await env.count() == 5


@pytest.mark.asyncio
async def test_exhausted_limit_is_refused_before_fetch(env):
    user_id, merge_id = await env.setup(used=5)
    storage = FakeStorage()
    with pytest.raises(HTTPException) as exc:
        await env.download(user_id, merge_id, storage)
    assert exc.value.status_code == 403
    assert storage.calls == []
    assert await env.count() == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("remove_watermark", [False, True])
async def test_free_user_gets_403(env, remove_watermark):
    env.tier.return_value = SubscriptionTier.FREE
    user_id, merge_id = await env.setup()
    storage = FakeStorage()
    with pytest.raises(HTTPException) as exc:
        await env.download(
            user_id, merge_id, storage, remove_watermark=remove_watermark
        )
    assert exc.value.status_code == 403
    assert storage.calls == []
    assert await env.count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "remove_watermark, expected",
    [(False, "marked.mp4"), (True, "clean.mp4")],
)
async def test_paid_watermark_choice_unchanged(env, remove_watermark, expected):
    user_id, merge_id = await env.setup(url="/static/marked.mp4")
    async with env.sessions() as session:
        await session.execute(
            text("UPDATE merge_operations SET clean_file_url = '/static/clean.mp4'")
        )
        await session.commit()
    storage = FakeStorage()
    await env.download(user_id, merge_id, storage, remove_watermark=remove_watermark)
    assert storage.calls == [expected]
    assert await env.count() == 1
