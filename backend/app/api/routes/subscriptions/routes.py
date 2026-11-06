from fastapi import APIRouter, Depends, HTTPException, Request
from typing import List
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession
from datetime import datetime
import json
import logging
import uuid

from app.subscriptions.schemas import (
    UserSubscription,
    SubscriptionTierInfo,
    CheckoutSessionCreate,
    CheckoutSessionResponse,
    SubscriptionUsageStats,
    SubscriptionCancelRequest,
    SubscriptionCancelResponse,
    SubscriptionStatusResponse,
    WebhookEvent,
)
from app.core.database import get_session
from app.core.auth import get_current_active_user
from app.subscriptions.models import UserSubscription
from app.api.services.subscription import SubscriptionManager, SubscriptionTier
from app.core.services.stripe import stripe_service
from app.core.config import settings
from app.credits.service import CreditService
from app.credits.constants import TIER_CREDIT_GRANTS_BY_ENUM
from app.auth.models import User

router = APIRouter()

logger = logging.getLogger(__name__)


@router.get("/current", response_model=UserSubscription)
async def get_current_subscription(
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Get the current user's subscription"""
    # try:
    manager = SubscriptionManager(session)
    subscription = await manager.get_subscription(current_user.id)

    if not subscription:
        # Return free tier if no subscription exists
        # Construct a default free subscription object (not saved to DB)
        return {
            "id": str(uuid.uuid4()),  # Temporary ID
            "user_id": str(current_user.id),
            "tier": SubscriptionTier.FREE,
            "status": "active",
            "video_quality": "720p",
            "has_watermark": True,
            "created_at": current_user.created_at,
            "updated_at": current_user.updated_at,
        }

    # Convert UUIDs to strings for response
    return {
        "id": str(subscription.id),
        "user_id": str(subscription.user_id),
        "tier": subscription.tier,
        "status": subscription.status,
        "stripe_customer_id": subscription.stripe_customer_id,
        "stripe_subscription_id": subscription.stripe_subscription_id,
        "stripe_price_id": subscription.stripe_price_id,
        "video_quality": subscription.video_quality,
        "has_watermark": subscription.has_watermark,
        "current_period_start": subscription.current_period_start,
        "current_period_end": subscription.current_period_end,
        "next_billing_date": subscription.next_billing_date,
        "cancel_at_period_end": subscription.cancel_at_period_end,
        "cancelled_at": subscription.cancelled_at,
        "created_at": subscription.created_at,
        "updated_at": subscription.updated_at,
    }

    # except Exception as e:
    #     print(f"[SubscriptionsAPI] Error getting current subscription: {e}")
    #     raise HTTPException(status_code=500, detail="Failed to get subscription")


@router.post("/checkout", response_model=CheckoutSessionResponse)
async def create_checkout_session(
    checkout_data: CheckoutSessionCreate,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Create a Stripe checkout session for subscription"""
    try:
        manager = SubscriptionManager(session)

        # Disable backend integration for pro tier if needed (logic from original code)
        # if checkout_data.tier == SubscriptionTier.PRO:
        #     raise HTTPException(status_code=400, detail="Pro tier is coming soon")

        # Create or get Stripe customer
        customer_id = await stripe_service.create_or_get_customer(
            user_id=current_user.id,
            email=current_user.email,
            name=current_user.full_name,
        )

        # Create checkout session
        session_data = await manager.create_checkout_session(
            user_id=str(current_user.id),
            tier=checkout_data.tier,
            success_url=str(checkout_data.success_url),
            cancel_url=str(checkout_data.cancel_url),
            billing_period=checkout_data.billing_period or "monthly",
            customer_id=customer_id,
            customer_email=current_user.email,
            customer_name=current_user.full_name,
        )

        return session_data

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        print(f"[SubscriptionsAPI] Error creating checkout session: {e}")
        raise HTTPException(status_code=500, detail="Failed to create checkout session")


@router.post("/webhook")
async def handle_stripe_webhook(
    request: Request, session: AsyncSession = Depends(get_session)
):
    """Handle Stripe webhook events"""
    try:
        payload = await request.body()
        signature = request.headers.get("stripe-signature")

        if not signature:
            raise HTTPException(status_code=400, detail="Missing Stripe signature")

        # Handle webhook signature verification via stripe_service
        event_data = await stripe_service.handle_webhook(payload, signature)

        # Process event via manager
        manager = SubscriptionManager(session)
        await manager.handle_subscription_webhook(event_data["event_type"], event_data)

        return {"status": "success"}

    except Exception as e:
        print(f"[SubscriptionsAPI] Error handling webhook: {e}")
        raise HTTPException(status_code=500, detail="Webhook processing failed")


@router.get("/usage")
async def get_usage_stats(
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Get current usage statistics with credit balance"""
    try:
        manager = SubscriptionManager(session)
        usage_stats = await manager.check_usage_limits(current_user.id)

        # Get credit balance via CreditService
        credit_service = CreditService(session)
        effective_balance = await credit_service.get_effective_balance(current_user.id)

        return {
            "current_period_videos": usage_stats["current_usage"]["video"],
            "effective_balance": effective_balance,
            "available_credits": effective_balance,
            "period_start": datetime.fromisoformat(
                usage_stats["current_usage"]["period_start"]
            ),
            "period_end": datetime.fromisoformat(
                usage_stats["current_usage"]["period_end"]
            ),
        }

    except Exception as e:
        print(f"[SubscriptionsAPI] Error getting usage stats: {e}")
        raise HTTPException(status_code=500, detail="Failed to get usage statistics")


@router.get("/status", response_model=SubscriptionStatusResponse)
async def get_subscription_status(
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Get canonical subscription status for the current user."""
    try:
        manager = SubscriptionManager(session)
        return await manager.get_subscription_status(current_user.id)
    except Exception as e:
        print(f"[SubscriptionsAPI] Error getting subscription status: {e}")
        raise HTTPException(status_code=500, detail="Failed to get subscription status")


@router.get("/tiers", response_model=List[SubscriptionTierInfo])
async def get_subscription_tiers(session: AsyncSession = Depends(get_session)):
    """Get available subscription tiers"""
    # try:
    manager = SubscriptionManager(session)
    tiers_data = manager.get_all_tiers()

    # Map to SubscriptionTierInfo schema
    mapped_tiers = []
    for tier_info in tiers_data:
        features = tier_info.get("features", {})
        mapped_tiers.append(
            {
                "tier": tier_info["tier"],
                "display_name": tier_info.get(
                    "display_name", tier_info["tier"].title()
                ),
                "description": tier_info.get("description", ""),
                "monthly_price": tier_info.get("monthly_price", 0),
                # KAN-310: credit count comes from app/credits/constants.py
                "monthly_credits": TIER_CREDIT_GRANTS_BY_ENUM.get(tier_info["tier"]),
                "monthly_video_limit": "unlimited",
                "video_quality": tier_info.get(
                    "video_quality", features.get("max_resolution", "720p")
                ),
                "has_watermark": tier_info.get(
                    "has_watermark", features.get("watermark", False)
                ),
                "max_video_duration": tier_info.get(
                    "max_video_duration", features.get("max_video_duration")
                ),
                "priority_processing": tier_info.get(
                    "priority_processing", features.get("priority", 0) > 0
                ),
                "features": features,
                "feature_highlights": tier_info.get("feature_highlights", []),
                "display_order": tier_info.get(
                    "display_order", features.get("priority", 0)
                ),
                "is_active": tier_info.get("is_active", True),
            }
        )

    return mapped_tiers

    # except Exception as e:
    #     print(f"[SubscriptionsAPI] Error getting subscription tiers: {e}")
    #     raise HTTPException(status_code=500, detail="Failed to get subscription tiers")


@router.get("/watermark-status")
async def get_watermark_status(
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """
    Check watermark status for the current user.

    All tiers have watermark ON by default. Paid tiers (Basic+) can
    choose to remove watermark at the point of download.
    """
    manager = SubscriptionManager(session)
    tier = await manager.get_user_tier(current_user.id)
    tier_limits = manager.TIER_LIMITS.get(
        tier, manager.TIER_LIMITS[SubscriptionTier.FREE]
    )

    return {
        "has_watermark": True,  # Always true — watermark is on by default for all tiers
        "can_remove_watermark": tier_limits.get("can_remove_watermark", False),
        "tier": tier.value,
    }


class WatermarkToggleRequest(SQLModel):
    """KAN-140: the download-dialog watermark choice for paid tiers."""

    remove_watermark: bool


@router.post("/watermark-toggle")
async def set_watermark_toggle(
    payload: WatermarkToggleRequest,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Turn the burnt-in watermark off (or back on) for this user's downloads.

    Watermark is ON by default on every tier. Only tiers with
    can_remove_watermark (Basic and above) may switch it off; Free gets 403.
    Each request re-checks the tier, so a downgrade takes the ability away
    immediately instead of trusting a stored flag.
    """
    manager = SubscriptionManager(session)
    tier = await manager.get_user_tier(current_user.id)
    tier_limits = manager.TIER_LIMITS.get(
        tier, manager.TIER_LIMITS[SubscriptionTier.FREE]
    )
    can_remove = bool(tier_limits.get("can_remove_watermark", False))

    if payload.remove_watermark and not can_remove:
        raise HTTPException(
            status_code=403,
            detail="Your plan keeps the watermark on downloads. Upgrade to remove it.",
        )

    stmt = select(UserSubscription).where(UserSubscription.user_id == current_user.id)
    result = await session.exec(stmt)
    subscription = result.first()

    if not subscription:
        # No subscription row (free user): the policy value is ON and there is
        # nothing to persist; the refusal above already handled removal.
        return {
            "has_watermark": True,
            "can_remove_watermark": can_remove,
            "tier": tier.value,
            "persisted": False,
        }

    subscription.has_watermark = not payload.remove_watermark
    session.add(subscription)
    await session.commit()
    await session.refresh(subscription)

    logger.info(
        "[KAN-140] Watermark toggle for user %s: has_watermark=%s (tier %s)",
        current_user.id,
        subscription.has_watermark,
        tier.value,
    )

    return {
        "has_watermark": subscription.has_watermark,
        "can_remove_watermark": can_remove,
        "tier": tier.value,
        "persisted": True,
    }


@router.get("/download-status")
async def get_download_status(
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Get the current user's download status including today's count and limits"""
    try:
        manager = SubscriptionManager(session)
        status = await manager.get_download_status(current_user.id)
        return status
    except Exception as e:
        print(f"[SubscriptionsAPI] Error getting download status: {e}")
        raise HTTPException(status_code=500, detail="Failed to get download status")


@router.post("/cancel", response_model=SubscriptionCancelResponse)
async def cancel_subscription(
    cancel_data: SubscriptionCancelRequest = SubscriptionCancelRequest(),
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Cancel the current user's subscription"""
    try:
        immediate = bool(cancel_data.immediate)
        if cancel_data.cancel_at_period_end is not None:
            immediate = not cancel_data.cancel_at_period_end

        if immediate and not settings.ALLOW_IMMEDIATE_CANCEL:
            raise HTTPException(
                status_code=409,
                detail="Immediate subscription cancellation is not enabled",
            )

        manager = SubscriptionManager(session)
        result = await manager.cancel_subscription(
            current_user.id, immediate=immediate
        )
        # Convert UUID to string
        result["subscription_id"] = str(result["subscription_id"])
        return result

    except HTTPException:
        raise

    except ValueError as e:
        detail = str(e)
        status_code = 409 if "already cancelled" in detail else 404
        raise HTTPException(status_code=status_code, detail=detail)
    except Exception as e:
        print(f"[SubscriptionsAPI] Error cancelling subscription: {e}")
        raise HTTPException(status_code=500, detail="Failed to cancel subscription")


@router.post("/reactivate")
async def reactivate_subscription(
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_active_user),
):
    """Reactivate a cancelled subscription"""
    try:
        manager = SubscriptionManager(session)
        result = await manager.reactivate_subscription(current_user.id)
        return result

    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        print(f"[SubscriptionsAPI] Error reactivating subscription: {e}")
        raise HTTPException(status_code=500, detail="Failed to reactivate subscription")
