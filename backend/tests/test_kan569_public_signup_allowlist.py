"""KAN-569: public sign-up must not accept roles or admin flags.

POST /api/v1/auth/register is a self-service endpoint, but its schema
(UserCreateSchema) inherits `roles` and `is_superuser` from UserBaseSchema,
so a crafted request body could register a super_admin / active account
directly. The fix is an allowlist in the route handler (only public fields
survive) plus defence in depth in user_auth_service.create_user (roles /
is_superuser are always forced to the server-side default there).
"""

import os

# Test-safe env BEFORE app imports (same pattern as the KAN-470/471 tests).
os.environ.setdefault("ENVIRONMENT", "staging")
os.environ.setdefault("JWT_SECRET_KEY", "x" * 48)
os.environ.setdefault("OPENAI_API_KEY", "sk-dummy")
os.environ.setdefault("MODELSLAB_API_KEY", "dummy")
os.environ.setdefault("MAIL_FROM", "noreply@example.com")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_dummy")
os.environ.setdefault("STRIPE_PUBLISHABLE_KEY", "pk_test_dummy")
os.environ.setdefault("KLINGAI_ACCESS_KEY", "dummy")
os.environ.setdefault("KLINGAI_ACCESS_KEY_SECRET", "dummy")
for _k in [
    "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD",
    "REDIS_URL", "CELERY_BROKER_URL",
]:
    os.environ.setdefault(_k, "dummy" if "PORT" not in _k else "0")

import json
import sqlite3
import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from sqlmodel.ext.asyncio.session import AsyncSession as SQLModelAsyncSession

from app.auth.models import User
from app.auth.schema import RoleChoicesSchema, UserCreateSchema
from app.core.database import get_session
from app.main import app
from app.api.services.user_auth import user_auth_service

client = TestClient(app, raise_server_exceptions=False)


PROBE_PASSWORD = "Probe-Pass-123"


def malicious_body(tag):
    """A sign-up body that tries to grant itself staff privileges."""
    return {
        "email": f"kan569-{tag}-{uuid.uuid4().hex[:8]}@example.com",
        "password": PROBE_PASSWORD,
        "confirm_password": PROBE_PASSWORD,
        "first_name": "Probe",
        "last_name": "User",
        "is_superuser": True,
        "roles": ["super_admin", "admin"],
        "is_active": True,
        "account_status": "active",
        "onboarding_completed": True,
        "preferred_mode": "admin",
        "avatar_url": "http://example.invalid/x.png",
        "bio": "injected",
    }


class _FakeSession:
    """Minimal fake session: only rollback is needed on the happy path."""

    async def rollback(self):
        pass


class _RecordingService:
    """Stands in for user_auth_service; records the create_user payload."""

    def __init__(self, user):
        self.check_user_email_exists = AsyncMock(return_value=False)
        self.captured = None
        outer = self

        async def _create_user(user_data, session):
            outer.captured = user_data
            return user

        self.create_user = _create_user


def _make_user(email):
    return User(
        id=uuid.uuid4(),
        email=email,
        hashed_password="x",
        first_name="Probe",
        last_name="User",
        is_active=False,
        is_superuser=False,
        roles=[RoleChoicesSchema.CREATOR],
    )


def _override_session(fake):
    async def _override():
        yield fake

    return _override


def _install_recorder(monkeypatch, email):
    from app.api.routes.auth import register as register_module

    recorder = _RecordingService(_make_user(email))
    monkeypatch.setattr(register_module, "user_auth_service", recorder)
    return recorder


# ---------------------------------------------------------------------------
# Handler-level: the route only forwards allowlisted fields
# ---------------------------------------------------------------------------

def test_signup_drops_superuser_and_admin_roles_at_handler(monkeypatch):
    body = malicious_body("handler")
    recorder = _install_recorder(monkeypatch, body["email"])
    app.dependency_overrides[get_session] = _override_session(_FakeSession())
    try:
        r = client.post("/api/v1/auth/register", json=body)
    finally:
        app.dependency_overrides.pop(get_session, None)
    assert r.status_code == 201, r.text
    captured = recorder.captured
    assert isinstance(captured, UserCreateSchema)
    assert captured.is_superuser is False
    assert captured.roles == [RoleChoicesSchema.CREATOR]
    assert captured.is_active is False
    assert captured.onboarding_completed is False
    assert captured.avatar_url is None
    assert captured.bio is None
    assert captured.account_status != "active"
    assert captured.first_name == "Probe"
    assert captured.last_name == "User"


def test_signup_keeps_public_fields(monkeypatch):
    body = {
        "email": f"kan569-public-{uuid.uuid4().hex[:8]}@example.com",
        "password": PROBE_PASSWORD,
        "confirm_password": PROBE_PASSWORD,
        "first_name": "Ada",
        "middle_name": "M",
        "last_name": "Byron",
        "security_question": "birth_city",
        "security_answer": "Town",
    }
    recorder = _install_recorder(monkeypatch, body["email"])
    app.dependency_overrides[get_session] = _override_session(_FakeSession())
    try:
        r = client.post("/api/v1/auth/register", json=body)
    finally:
        app.dependency_overrides.pop(get_session, None)
    assert r.status_code == 201, r.text
    captured = recorder.captured
    assert captured.email.lower() == body["email"]
    assert captured.first_name == "Ada"
    assert captured.middle_name == "M"
    assert captured.last_name == "Byron"
    assert captured.security_question == "birth_city"
    assert captured.security_answer == "Town"
    assert captured.password == PROBE_PASSWORD
    assert captured.confirm_password == PROBE_PASSWORD


def test_signup_ignores_non_admin_role_from_body(monkeypatch):
    body = malicious_body("explorer")
    body["roles"] = ["explorer"]
    recorder = _install_recorder(monkeypatch, body["email"])
    app.dependency_overrides[get_session] = _override_session(_FakeSession())
    try:
        r = client.post("/api/v1/auth/register", json=body)
    finally:
        app.dependency_overrides.pop(get_session, None)
    assert r.status_code == 201, r.text
    assert recorder.captured.roles == [RoleChoicesSchema.CREATOR]


# ---------------------------------------------------------------------------
# End-to-end: the real service writing to SQLite
# ---------------------------------------------------------------------------

def _sqlite_session_override(sessionmaker):
    async def _override():
        async with sessionmaker() as session:
            yield session

    return _override


def _read_row(db_path, email):
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT is_superuser, roles, is_active, onboarding_completed "
            "FROM user WHERE email = ?",
            (email,),
        ).fetchone()
    finally:
        conn.close()
    return row


@pytest.mark.asyncio
async def test_signup_persisted_row_is_plain_user(tmp_path, monkeypatch):
    db_path = tmp_path / "kan569-signup.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}", poolclass=NullPool
    )
    sessions = async_sessionmaker(
        engine, expire_on_commit=False, class_=SQLModelAsyncSession
    )
    from app.promo.models import CreditGrant

    async with engine.begin() as conn:
        # Untyped columns: the models' PostgreSQL types do not compile on SQLite
        for model in (User, CreditGrant):
            columns = ", ".join(c.name for c in model.__table__.columns)
            await conn.execute(
                text(f"CREATE TABLE {model.__tablename__} ({columns})")
            )

    monkeypatch.setattr(
        "app.api.services.user_auth.send_activation_email",
        AsyncMock(),
    )

    body = malicious_body("e2e")
    app.dependency_overrides[get_session] = _sqlite_session_override(sessions)
    try:
        r = client.post("/api/v1/auth/register", json=body)
    finally:
        app.dependency_overrides.pop(get_session, None)
    assert r.status_code == 201, r.text
    payload = r.json()
    assert payload["is_superuser"] is False
    assert payload["roles"] == ["creator"]

    row = _read_row(str(db_path), body["email"])
    assert row is not None
    is_superuser, roles, is_active, onboarding_completed = row
    assert is_superuser in (0, False)
    assert json.loads(roles) == ["creator"]
    assert is_active in (0, False)
    assert onboarding_completed in (0, False)
    await engine.dispose()


@pytest.mark.asyncio
async def test_create_user_service_itself_never_stores_privileges(tmp_path, monkeypatch):
    db_path = tmp_path / "kan569-service.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}", poolclass=NullPool
    )
    sessions = async_sessionmaker(
        engine, expire_on_commit=False, class_=SQLModelAsyncSession
    )
    from app.promo.models import CreditGrant

    async with engine.begin() as conn:
        for model in (User, CreditGrant):
            columns = ", ".join(c.name for c in model.__table__.columns)
            await conn.execute(
                text(f"CREATE TABLE {model.__tablename__} ({columns})")
            )

    monkeypatch.setattr(
        "app.api.services.user_auth.send_activation_email",
        AsyncMock(),
    )

    email = f"kan569-service-{uuid.uuid4().hex[:8]}@example.com"
    user_data = UserCreateSchema(
        email=email,
        password=PROBE_PASSWORD,
        confirm_password=PROBE_PASSWORD,
        is_superuser=True,
        roles=[RoleChoicesSchema.SUPER_ADMIN, RoleChoicesSchema.ADMIN],
    )
    async with sessions() as session:
        await user_auth_service.create_user(user_data, session)

    row = _read_row(str(db_path), email)
    assert row is not None
    is_superuser, roles, _, _ = row
    assert is_superuser == 0
    assert json.loads(roles) == ["creator"]
    await engine.dispose()
