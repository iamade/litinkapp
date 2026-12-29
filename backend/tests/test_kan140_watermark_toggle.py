"""KAN-140: watermark is ON by default on every tier; paid tiers may toggle it
off at download; Free may not.

The ticket's backend list asked for a toggle endpoint
(POST /subscriptions/watermark-toggle) that returns 403 for Free. The tier
table already carries watermark=True everywhere and can_remove_watermark for
Basic and above, so the endpoint re-checks the tier on every request instead of
trusting a stored flag (a downgrade takes the ability away immediately).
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
from fastapi import HTTPException

from app.api.routes.subscriptions import routes as sub_routes
from app.api.services.subscription import SubscriptionManager, SubscriptionTier


class _Result:
    def __init__(self, first=None):
        self._first = first

    def first(self):
        return self._first


class _Session:
    def __init__(self, sub):
        self.sub = sub
        self.commits = 0

    async def exec(self, statement):
        return _Result(self.sub)

    def add(self, item):
        self.sub = item

    async def commit(self):
        self.commits += 1

    async def refresh(self, item):
        pass


class _User:
    id = uuid.uuid4()


class _Sub:
    def __init__(self, has_watermark=True):
        self.has_watermark = has_watermark


def _patch_tier(monkeypatch, tier):
    async def fake_tier(self, user_id):
        return tier

    monkeypatch.setattr(SubscriptionManager, "get_user_tier", fake_tier)


@pytest.mark.asyncio
async def test_free_tier_cannot_remove_the_watermark(monkeypatch):
    _patch_tier(monkeypatch, SubscriptionTier.FREE)
    session = _Session(_Sub(has_watermark=True))
    payload = sub_routes.WatermarkToggleRequest(remove_watermark=True)

    with pytest.raises(HTTPException) as exc:
        await sub_routes.set_watermark_toggle(payload, session, _User())
    assert exc.value.status_code == 403
    assert "Upgrade" in exc.value.detail
    # nothing was written
    assert session.commits == 0
    assert session.sub.has_watermark is True


@pytest.mark.asyncio
async def test_paid_tier_toggles_off_and_back(monkeypatch):
    _patch_tier(monkeypatch, SubscriptionTier.BASIC)
    session = _Session(_Sub(has_watermark=True))
    user = _User()

    off = await sub_routes.set_watermark_toggle(
        sub_routes.WatermarkToggleRequest(remove_watermark=True), session, user
    )
    assert off["has_watermark"] is False
    assert off["can_remove_watermark"] is True
    assert off["persisted"] is True
    assert session.sub.has_watermark is False

    back = await sub_routes.set_watermark_toggle(
        sub_routes.WatermarkToggleRequest(remove_watermark=False), session, user
    )
    assert back["has_watermark"] is True
    assert session.sub.has_watermark is True


@pytest.mark.asyncio
async def test_free_tier_status_reports_watermark_on(monkeypatch):
    _patch_tier(monkeypatch, SubscriptionTier.FREE)
    session = _Session(None)
    out = await sub_routes.set_watermark_toggle(
        sub_routes.WatermarkToggleRequest(remove_watermark=False), session, _User()
    )
    assert out["has_watermark"] is True
    assert out["can_remove_watermark"] is False
    assert out["persisted"] is False


def test_every_tier_defaults_the_watermark_on():
    """Policy: watermark ON by default on all tiers, removal only where allowed."""
    for tier, limits in SubscriptionManager.TIER_LIMITS.items():
        assert limits.get("watermark", True) is True, f"{tier} watermark default drifted"
    assert SubscriptionManager.TIER_LIMITS[SubscriptionTier.FREE].get(
        "can_remove_watermark", False
    ) is False
    for paid in (SubscriptionTier.BASIC, SubscriptionTier.PRO):
        assert SubscriptionManager.TIER_LIMITS[paid].get("can_remove_watermark") is True
