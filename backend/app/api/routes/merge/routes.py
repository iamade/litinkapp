from datetime import datetime
from typing import Any, Optional, List
import uuid
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    UploadFile,
    File,
    Form,
    BackgroundTasks,
)
from fastapi.responses import StreamingResponse
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel import select

from app.merges.schemas import (
    MergeManualRequest,
    MergeManualResponse,
    MergeStatus,
    MergeStatusResponse,
    MergePreviewRequest,
    MergePreviewResponse,
    MergeOperation as MergeOperationSchema,
    MergeError,
)
from app.merges.models import MergeOperation
from app.videos.models import VideoGeneration
from app.core.database import get_session
from app.core.auth import get_current_active_user
from app.core.config import settings
from app.core.services.storage import storage_service
from app.api.services.subscription import SubscriptionManager
import json
import os
import re
import mimetypes
import io
import unicodedata
from urllib.parse import quote

router = APIRouter()


def get_current_user_id(current_user: Any) -> str:
    """Return authenticated user id from SQLModel/Pydantic User or legacy dict."""
    if isinstance(current_user, dict):
        user_id = current_user.get("id")
    else:
        user_id = getattr(current_user, "id", None)

    if user_id is None:
        raise HTTPException(status_code=401, detail="Could not validate credentials")

    return str(user_id)


def get_current_user_log_id(current_user: Any) -> Optional[str]:
    """Best-effort user id for logs without assuming dict-like access."""
    try:
        return get_current_user_id(current_user)
    except HTTPException:
        return None


def build_attachment_disposition(filename: str, fallback_stem: str) -> str:
    """Content-Disposition with a quoted ASCII filename and an RFC 5987
    filename*."""
    def to_ascii(text: str) -> str:
        text = unicodedata.normalize("NFKD", text)
        text = text.encode("ascii", "ignore").decode("ascii")
        # Drop control characters (CR/LF) and the quoted-string specials.
        return re.sub(r'[^ -~]|["\\]', "_", text)

    # Split first: stripping a fully non-Latin stem must not leave just ".mp4".
    stem, extension = (to_ascii(part) for part in os.path.splitext(filename))
    if not any(char.isalnum() for char in stem):
        stem = fallback_stem
    ascii_name = stem + extension
    encoded_name = quote(filename, safe="", errors="replace")
    return (
        f"attachment; filename=\"{ascii_name}\"; "
        f"filename*=UTF-8''{encoded_name}"
    )


def validate_ffmpeg_params(ffmpeg_params: dict) -> None:
    """Validate FFmpeg parameters for security"""
    if not ffmpeg_params:
        return

    # Dangerous parameters that should not be allowed
    dangerous_params = [
        "f",
        "format",  # Format specification
        "i",  # Input file (should be controlled)
        "y",  # Overwrite (handled internally)
        "n",  # No overwrite
        "stream_loop",  # Infinite loops
        "loop",  # Infinite loops
        "t",
        "to",
        "ss",
        "sseof",  # Time-based parameters (controlled)
    ]

    for param in dangerous_params:
        if param in ffmpeg_params:
            raise HTTPException(
                status_code=400,
                detail=f"FFmpeg parameter '{param}' is not allowed for security reasons",
            )

    # Validate custom filters for dangerous operations
    custom_filters = ffmpeg_params.get("custom_filters", [])
    dangerous_filters = ["eval", "sendcmd", "zmq", "frei0r"]

    for filter_str in custom_filters:
        for dangerous in dangerous_filters:
            if dangerous in filter_str.lower():
                raise HTTPException(
                    status_code=400,
                    detail=f"FFmpeg filter containing '{dangerous}' is not allowed",
                )


def validate_file_upload(file: UploadFile) -> None:
    """Validate uploaded file"""
    # Check file size (max 500MB)
    max_size = 500 * 1024 * 1024  # 500MB
    if hasattr(file, "size") and file.size > max_size:
        raise HTTPException(
            status_code=400, detail="File size exceeds maximum allowed size (500MB)"
        )

    # Check file type
    allowed_types = [
        "video/mp4",
        "video/webm",
        "video/mov",
        "video/avi",
        "audio/mp3",
        "audio/wav",
        "audio/m4a",
        "audio/aac",
    ]

    if hasattr(file, "content_type") and file.content_type not in allowed_types:
        raise HTTPException(
            status_code=400,
            detail=f"File type {file.content_type} not allowed. Allowed types: {', '.join(allowed_types)}",
        )


@router.post("/manual", response_model=MergeManualResponse)
async def start_manual_merge(
    request: MergeManualRequest,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    current_user: Any = Depends(get_current_active_user),
):
    """Start a manual merge operation with user-controlled parameters"""
    try:
        user_id = get_current_user_id(current_user)
        # Validate FFmpeg parameters
        if request.ffmpeg_params:
            validate_ffmpeg_params(request.ffmpeg_params.dict())

        # If video_generation_id is provided, verify access
        if request.video_generation_id:
            stmt = select(VideoGeneration).where(
                VideoGeneration.id == uuid.UUID(request.video_generation_id),
                VideoGeneration.user_id == uuid.UUID(user_id),
            )
            result = await session.exec(stmt)
            video_gen = result.first()

            if not video_gen:
                raise HTTPException(
                    status_code=404,
                    detail="Video generation not found or access denied",
                )

        # Generate merge ID
        merge_id = uuid.uuid4()

        # Create merge operation record
        merge_op = MergeOperation(
            id=merge_id,
            user_id=uuid.UUID(user_id),
            video_generation_id=(
                uuid.UUID(request.video_generation_id)
                if request.video_generation_id
                else None
            ),
            merge_status="PENDING",
            progress=0,
            input_sources=[source.dict() for source in request.input_sources],
            quality_tier=request.quality_tier.value,
            output_format=request.output_format.value,
            ffmpeg_params=(
                request.ffmpeg_params.dict() if request.ffmpeg_params else None
            ),
            merge_name=request.merge_name,
        )

        session.add(merge_op)
        await session.commit()
        await session.refresh(merge_op)

        # Start background merge task
        background_tasks.add_task(
            process_manual_merge, str(merge_id), request, user_id
        )

        # Estimate processing time based on input sources
        estimated_duration = (
            len(request.input_sources) * 30
        )  # Rough estimate: 30s per source

        return MergeManualResponse(
            merge_id=str(merge_id),
            status=MergeStatus.PENDING,
            message="Manual merge operation started",
            estimated_duration=estimated_duration,
            queue_position=1,  # TODO: Implement proper queue management
        )

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/preview", response_model=MergePreviewResponse)
async def generate_merge_preview(
    request: MergePreviewRequest,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    current_user: Any = Depends(get_current_active_user),
):
    """Generate a preview of the merge operation without full processing"""
    try:
        user_id = get_current_user_id(current_user)
        # Validate FFmpeg parameters
        if request.ffmpeg_params:
            validate_ffmpeg_params(request.ffmpeg_params.dict())

        # Generate preview ID
        preview_id = str(uuid.uuid4())

        # Start background preview task
        background_tasks.add_task(
            process_merge_preview, preview_id, request, user_id
        )

        return MergePreviewResponse(
            preview_url="",  # Will be updated when processing completes
            preview_duration=request.preview_duration,
            status="processing",
            message="Preview generation started",
        )

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/status/{merge_id}", response_model=MergeStatusResponse)
async def get_merge_status(
    merge_id: str,
    session: AsyncSession = Depends(get_session),
    current_user: Any = Depends(get_current_active_user),
):
    """Check the status and progress of a merge operation"""
    try:
        user_id = get_current_user_id(current_user)
        print(
            f"[MERGE STATUS] Checking status for merge_id: {merge_id}, user: {get_current_user_log_id(current_user)}"
        )

        # Query merge operation from database
        stmt = select(MergeOperation).where(
            MergeOperation.id == uuid.UUID(merge_id),
            MergeOperation.user_id == uuid.UUID(user_id),
        )
        result = await session.exec(stmt)
        merge_op = result.first()

        if not merge_op:
            raise HTTPException(
                status_code=404, detail="Merge operation not found or access denied"
            )

        # Map database status to enum
        status_map = {
            "PENDING": MergeStatus.PENDING,
            "IN_PROGRESS": MergeStatus.PROCESSING,
            "COMPLETED": MergeStatus.COMPLETED,
            "FAILED": MergeStatus.FAILED,
        }

        status = status_map.get(merge_op.merge_status, MergeStatus.PENDING)

        # Determine current step based on status and progress
        current_step = "Initializing"
        if status == MergeStatus.PROCESSING:
            progress = merge_op.progress
            if progress < 25:
                current_step = "Preparing input files"
            elif progress < 50:
                current_step = "Processing files"
            elif progress < 85:
                current_step = "Merging content"
            else:
                current_step = "Finalizing upload"
        elif status == MergeStatus.COMPLETED:
            current_step = "Complete"
        elif status == MergeStatus.FAILED:
            current_step = "Failed"

        response = MergeStatusResponse(
            merge_id=str(merge_op.id),
            status=status,
            progress_percentage=merge_op.progress,
            current_step=current_step,
            output_url=merge_op.output_file_url,
            preview_url=merge_op.preview_url,
            error_message=merge_op.error_message,
            processing_stats=merge_op.processing_stats or {},
            created_at=merge_op.created_at,
            updated_at=merge_op.updated_at,
        )

        print(f"[MERGE STATUS] Response: {response.dict()}")
        return response

    except HTTPException:
        raise
    except Exception as e:
        print(f"[MERGE STATUS ERROR] {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{merge_id}/download")
async def download_merge_result(
    merge_id: str,
    remove_watermark: bool = False,
    session: AsyncSession = Depends(get_session),
    current_user: Any = Depends(get_current_active_user),
):
    """
    Download the completed merge result.

    Query params:
        remove_watermark (bool): If true, serves the clean (unwatermarked) version.
            Only available for paid tiers (Basic+). Free tier gets 403.
    """
    try:
        user_id = get_current_user_id(current_user)
        print(
            f"[MERGE DOWNLOAD] Downloading merge result for merge_id: {merge_id}, "
            f"user: {get_current_user_log_id(current_user)}, remove_watermark: {remove_watermark}"
        )

        # Validate merge_id format
        try:
            uuid.UUID(merge_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid merge ID format")

        # Query merge operation from database
        stmt = select(MergeOperation).where(
            MergeOperation.id == uuid.UUID(merge_id),
            MergeOperation.user_id == uuid.UUID(user_id),
        )
        result = await session.exec(stmt)
        merge_op = result.first()

        if not merge_op:
            raise HTTPException(
                status_code=404, detail="Merge operation not found or access denied"
            )

        # Check if merge operation is completed
        if merge_op.merge_status != "COMPLETED":
            raise HTTPException(
                status_code=400,
                detail=f"Merge operation is not completed. Current status: {merge_op.merge_status}",
            )

        # Check download limits + tier permissions (Free tier blocked, watermark toggle enforced).
        # Read-only: the download is recorded only after the file has been fetched.
        manager = SubscriptionManager(session)
        download_check = await manager.check_download(
            uuid.UUID(user_id),
            remove_watermark=remove_watermark,
        )
        if not download_check["can_download"]:
            raise HTTPException(
                status_code=403,
                detail=download_check["message"],
            )
        # Don't hold a database transaction open while fetching from storage
        await session.commit()

        # Determine which file to serve: clean or watermarked
        serve_clean = download_check.get("serve_clean", False)

        if serve_clean and merge_op.clean_file_url:
            output_file_url = merge_op.clean_file_url
        else:
            output_file_url = merge_op.output_file_url

        if not output_file_url:
            raise HTTPException(
                status_code=404,
                detail="Output file URL not found for completed merge operation",
            )

        # Legacy static URLs need their prefix removed. Keep object keys and
        # full storage URLs intact: storage.download strips the configured
        # bucket URL prefix without discarding the object's directories.
        if output_file_url.startswith("/static/"):
            storage_path = output_file_url[8:]
        else:
            storage_path = output_file_url

        # Download file from Local Storage
        try:
            file_content = await storage_service.download(storage_path)
            if not file_content:
                raise HTTPException(status_code=404, detail="File not found in storage")
        except HTTPException:
            raise
        except Exception as e:
            print(f"[MERGE DOWNLOAD] Error downloading from storage: {str(e)}")
            raise HTTPException(
                status_code=500, detail="Failed to download file from storage"
            )

        # Determine content type and filename
        content_type, _ = mimetypes.guess_type(storage_path)
        if not content_type:
            # Default to video/mp4 for merge operations
            content_type = "video/mp4"

        # Extract filename from storage path
        filename = os.path.basename(storage_path)
        if not filename:
            filename = f"merge_{merge_id}.mp4"

        # Create file-like object for streaming
        file_like = io.BytesIO(file_content)

        # Build the response first, so a failure here does not use up a download
        response = StreamingResponse(
            file_like,
            media_type=content_type,
            headers={
                "Content-Disposition": build_attachment_disposition(
                    filename, f"merge_{merge_id}"
                ),
                "Content-Length": str(len(file_content)),
            },
        )

        # Count the download. This re-checks the limit atomically, because other
        # requests may have used the remaining allowance during the fetch.
        record = await manager.check_and_record_download(
            uuid.UUID(user_id),
            merge_id=merge_id,
            resource_type="merge",
            remove_watermark=remove_watermark,
        )
        if not record["can_download"]:
            raise HTTPException(status_code=403, detail=record["message"])

        return response

    except HTTPException:
        raise
    except Exception as e:
        print(f"[MERGE DOWNLOAD ERROR] {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))


async def upload_file_to_storage(
    file: UploadFile, file_type: str, user_id: str
) -> tuple[str, int]:
    """Upload file to Storage and return public URL and file size"""
    try:
        # Read file content
        file_content = await file.read()
        file_size = len(file_content)

        # Create storage path with user organization
        if file_type == "video":
            folder = "videos"
            content_type = "video/mp4"
        elif file_type == "audio":
            folder = "audio"
            content_type = "audio/mp3"
        else:
            folder = "files"
            content_type = file.content_type or "application/octet-stream"

        # Generate unique filename
        file_extension = os.path.splitext(file.filename)[1] if file.filename else ".bin"
        unique_filename = f"{uuid.uuid4()}{file_extension}"
        storage_path = f"users/{user_id}/merge/{folder}/{unique_filename}"

        # Upload to Storage
        public_url = await storage_service.upload(
            file_content, storage_path, content_type
        )

        print(f"[FILE UPLOAD] File uploaded to storage: {public_url}")
        return public_url, file_size

    except Exception as e:
        print(f"[FILE UPLOAD ERROR] Failed to upload to storage: {str(e)}")
        raise


@router.post("/upload")
async def upload_merge_file(
    file: UploadFile = File(...),
    file_type: str = Form(..., description="Type of file: video or audio"),
    session: AsyncSession = Depends(get_session),
    current_user: Any = Depends(get_current_active_user),
):
    """Upload a file for use in merge operations"""
    try:
        user_id = get_current_user_id(current_user)
        print(
            f"[FILE UPLOAD] Starting upload for file: {file.filename}, type: {file_type}, user: {get_current_user_log_id(current_user)}"
        )

        # Validate file type
        if file_type not in ["video", "audio"]:
            raise HTTPException(
                status_code=400, detail="File type must be 'video' or 'audio'"
            )

        # Validate file
        validate_file_upload(file)
        print(f"[FILE UPLOAD] File validation passed")

        # Upload file to Storage
        file_url, file_size = await upload_file_to_storage(
            file, file_type, user_id
        )

        # Create merge operation record
        merge_id = uuid.uuid4()

        merge_op = MergeOperation(
            id=merge_id,
            user_id=uuid.UUID(user_id),
            merge_status="PENDING",
            progress=0,
            quality_tier="web",  # Default
            output_format="mp4",  # Default
        )

        # Set the appropriate file URL based on type
        if file_type == "video":
            merge_op.video_file_url = file_url
        elif file_type == "audio":
            merge_op.audio_file_url = file_url

        # Insert merge operation record
        session.add(merge_op)
        await session.commit()
        await session.refresh(merge_op)

        response = {
            "merge_id": str(merge_id),
            "file_url": file_url,
            "file_type": file_type,
            "file_size": file_size,
            "status": "uploaded",
            "message": f"{file_type.capitalize()} file uploaded successfully for merge operation",
        }

        print(f"[FILE UPLOAD] Upload completed: {response}")
        return response

    except HTTPException:
        raise
    except Exception as e:
        print(f"[FILE UPLOAD ERROR] {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))


# Background task functions
async def process_manual_merge(
    merge_id: str, request: MergeManualRequest, user_id: str
):
    """Process the manual merge operation in the background"""
    try:
        from app.tasks.merge_tasks import (
            process_manual_merge as task_process_manual_merge,
        )

        print(f"Processing manual merge {merge_id} for user {user_id}")

        # Call the actual merge task
        task_process_manual_merge.delay(merge_id, user_id)

    except Exception as e:
        print(f"Error processing manual merge {merge_id}: {str(e)}")
        # TODO: Update status to failed


async def process_merge_preview(
    preview_id: str, request: MergePreviewRequest, user_id: str
):
    """Process the merge preview in the background"""
    try:
        from app.tasks.merge_tasks import (
            process_merge_preview as task_process_merge_preview,
        )

        print(f"Processing merge preview {preview_id} for user {user_id}")

        # Call the actual preview task
        task_process_merge_preview.delay(preview_id, user_id)

    except Exception as e:
        print(f"Error processing merge preview {preview_id}: {str(e)}")
