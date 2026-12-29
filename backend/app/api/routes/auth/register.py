from fastapi import APIRouter, HTTPException, status, Depends
from app.core.database import get_session
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlalchemy.exc import IntegrityError

from app.core.logging import get_logger
from app.auth.schema import UserCreateSchema, UserReadSchema
from app.api.services.user_auth import user_auth_service

# KAN-569: public sign-up is a self-service endpoint, so the request body is
# untrusted. It must never carry roles, admin flags, or lifecycle state; those
# are server-side defaults. Staff privileges are granted only through internal
# staff paths (seeder / admin tooling), never from the public sign-up payload.
PUBLIC_SIGNUP_FIELDS = (
    "email",
    "password",
    "confirm_password",
    "first_name",
    "middle_name",
    "last_name",
    "security_question",
    "security_answer",
)

logger = get_logger()

router = APIRouter(prefix="/auth")


@router.post(
    "/register", response_model=UserReadSchema, status_code=status.HTTP_201_CREATED
)
async def register_user(
    user_data: UserCreateSchema, session: AsyncSession = Depends(get_session)
):
    """Register a new user with email verification"""
    try:
        # Check if user with this email already exists
        if await user_auth_service.check_user_email_exists(user_data.email, session):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "status": "error",
                    "message": "User with this email already exists",
                    "action": "Please use a different email or try logging in",
                },
            )

        # KAN-569: rebuild the payload from the public allowlist only, so any
        # roles / is_superuser / lifecycle fields in the body are dropped.
        safe_user_data = UserCreateSchema(
            **user_data.model_dump(include=PUBLIC_SIGNUP_FIELDS)
        )

        # Create new user (handles password hashing, activation email, etc.)
        new_user = await user_auth_service.create_user(safe_user_data, session)

        logger.info(
            f"New user {new_user.email} registered successfully, awaiting activation"
        )

        # Format response to match UserReadSchema
        return new_user

    except HTTPException as http_ex:
        await session.rollback()
        raise http_ex
    except IntegrityError as e:
        await session.rollback()
        if "ix_user_email" in str(e.orig) or "unique" in str(e.orig).lower():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "status": "error",
                    "message": "Email already in use",
                    "action": "Please use a different email or try logging in",
                },
            )
        logger.exception(f"Database integrity error during registration for {user_data.email}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "status": "error",
                "message": "Internal server error during registration",
                "action": "Please try again later or contact support",
            },
        )
    except Exception as e:
        # KAN-470: never reflect exception internals (may embed submitted
        # values) in the response body; full detail goes to server logs only.
        logger.exception(f"Failed to register user {user_data.email}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "status": "error",
                "message": "Internal server error during registration",
                "action": "Please try again later or contact support",
            },
        )
