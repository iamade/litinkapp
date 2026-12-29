"""KAN-542: ownership checks for the production-bible and cinematic-gate routes.

Every denial (foreign, missing, malformed or mismatched ID) raises the same
404 so a caller cannot tell whether another account's record exists.
Call these before any service call and outside any try block that maps
Exception to HTTP 500.
"""

from __future__ import annotations

import uuid
from typing import Any, Iterable, Optional

from fastapi import HTTPException
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.auth.models import User
from app.books.models import Chapter
from app.plots.models import Character
from app.projects.models import Artifact, Project
from app.videos.models import (
    AudioGeneration,
    DialogueManifest,
    ImageGeneration,
    LineTracking,
    SequenceUnit,
    ShotDiversityReport,
    VideoGeneration,
    VideoSegment,
)


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Not found")


def _as_uuid(value: Any) -> Optional[uuid.UUID]:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _parse_id(value: Any) -> uuid.UUID:
    parsed = _as_uuid(value)
    if parsed is None:
        raise _not_found()
    return parsed


def _owns(owner_id: Any, user: User) -> bool:
    return owner_id is not None and str(owner_id) == str(user.id)


async def _first(session: AsyncSession, *columns: Any, where: Iterable[Any]) -> Any:
    result = await session.exec(select(*columns).where(*where))
    return result.first()


async def require_project(session: AsyncSession, project_id: Any, user: User) -> Any:
    """Return (id, user_id, book_id) of a project owned by the user."""
    project = await _first(
        session,
        Project.id,
        Project.user_id,
        Project.book_id,
        where=[Project.id == _parse_id(project_id)],
    )
    if project is None or not _owns(project.user_id, user):
        raise _not_found()
    return project


async def require_video_generation(
    session: AsyncSession, vg_id: Any, user: User
) -> Any:
    """Return (id, user_id, chapter_id) of a generation owned by the user."""
    generation = await _first(
        session,
        VideoGeneration.id,
        VideoGeneration.user_id,
        VideoGeneration.chapter_id,
        where=[VideoGeneration.id == _parse_id(vg_id)],
    )
    if generation is None or not _owns(generation.user_id, user):
        raise _not_found()
    return generation


async def require_sequence_unit(session: AsyncSession, unit_id: Any, user: User) -> Any:
    """Return (id, video_generation_id) of a unit in an owned generation."""
    unit = await _first(
        session,
        SequenceUnit.id,
        SequenceUnit.video_generation_id,
        where=[SequenceUnit.id == _parse_id(unit_id)],
    )
    if unit is None:
        raise _not_found()
    await require_video_generation(session, unit.video_generation_id, user)
    return unit


async def require_line(session: AsyncSession, line_id: Any, user: User) -> Any:
    """Return a line whose generation is owned and whose unit is in that generation."""
    line = await _first(
        session,
        LineTracking.id,
        LineTracking.sequence_unit_id,
        LineTracking.video_generation_id,
        where=[LineTracking.id == _parse_id(line_id)],
    )
    if line is None:
        raise _not_found()
    unit = await require_sequence_unit(session, line.sequence_unit_id, user)
    if unit.video_generation_id != line.video_generation_id:
        raise _not_found()
    return line


async def require_diversity_report(
    session: AsyncSession, report_id: Any, user: User
) -> Any:
    """Return (id, video_generation_id) of a report on an owned generation."""
    report = await _first(
        session,
        ShotDiversityReport.id,
        ShotDiversityReport.video_generation_id,
        where=[ShotDiversityReport.id == _parse_id(report_id)],
    )
    if report is None:
        raise _not_found()
    await require_video_generation(session, report.video_generation_id, user)
    return report


async def require_manifest(
    session: AsyncSession,
    manifest_id: Any,
    user: User,
    project_id: Optional[uuid.UUID] = None,
) -> Any:
    """Return a manifest in an owned project (and in project_id when given)."""
    manifest = await _first(
        session,
        DialogueManifest.id,
        DialogueManifest.project_id,
        DialogueManifest.video_generation_id,
        where=[DialogueManifest.id == _parse_id(manifest_id)],
    )
    if manifest is None:
        raise _not_found()
    if project_id is not None and manifest.project_id != project_id:
        raise _not_found()
    await require_project(session, manifest.project_id, user)
    return manifest


async def _chapter_in_project(
    session: AsyncSession, chapter_id: Optional[uuid.UUID], project: Any
) -> bool:
    """chapter_id may hold a Project.id, an Artifact.id or a book Chapter.id."""
    if chapter_id is None:
        return False
    if chapter_id == project.id:
        return True
    artifact_id = await _first(
        session,
        Artifact.id,
        where=[Artifact.id == chapter_id, Artifact.project_id == project.id],
    )
    if artifact_id is not None:
        return True
    if project.book_id is None:
        return False
    book_chapter_id = await _first(
        session,
        Chapter.id,
        where=[Chapter.id == chapter_id, Chapter.book_id == project.book_id],
    )
    return book_chapter_id is not None


async def require_generation_in_project(
    session: AsyncSession, vg_id: Any, project: Any, user: User
) -> Any:
    """Require an owned generation that is linked to the given owned project."""
    generation = await require_video_generation(session, vg_id, user)
    if not await _chapter_in_project(session, generation.chapter_id, project):
        raise _not_found()
    return generation


async def require_audio_for_manifest(
    session: AsyncSession, audio_generation_id: Any, manifest: Any, user: User
) -> None:
    """Require owned audio that belongs with the manifest's generation or project."""
    audio = await _first(
        session,
        AudioGeneration.id,
        AudioGeneration.user_id,
        AudioGeneration.video_generation_id,
        AudioGeneration.chapter_id,
        where=[AudioGeneration.id == _parse_id(audio_generation_id)],
    )
    if audio is None:
        raise _not_found()

    generation = None
    if audio.video_generation_id is not None:
        generation = await require_video_generation(
            session, audio.video_generation_id, user
        )
    owner_id = audio.user_id
    if owner_id is None and generation is not None:
        owner_id = generation.user_id
    if not _owns(owner_id, user):
        raise _not_found()

    if generation is not None and manifest.video_generation_id is not None:
        if generation.id != manifest.video_generation_id:
            raise _not_found()
        return

    project = await require_project(session, manifest.project_id, user)
    if generation is not None and await _chapter_in_project(
        session, generation.chapter_id, project
    ):
        return
    if not await _chapter_in_project(session, audio.chapter_id, project):
        raise _not_found()


async def require_segment_in_generation(
    session: AsyncSession, shot_id: Any, vg_id: uuid.UUID
) -> uuid.UUID:
    """Require a video segment of this generation; return its ID."""
    segment_id = await _first(
        session,
        VideoSegment.id,
        where=[
            VideoSegment.id == _parse_id(shot_id),
            VideoSegment.video_generation_id == vg_id,
        ],
    )
    if segment_id is None:
        raise _not_found()
    return segment_id


async def require_shots_in_generation(
    session: AsyncSession, shot_ids: Iterable[Any], vg_id: uuid.UUID
) -> None:
    """Allow free-form labels; UUIDs must be segments or images of this generation."""
    wanted = {parsed for parsed in map(_as_uuid, shot_ids) if parsed is not None}
    for model in (VideoSegment, ImageGeneration):
        if not wanted:
            return
        result = await session.exec(
            select(model.id).where(
                model.id.in_(wanted), model.video_generation_id == vg_id
            )
        )
        wanted -= set(result.all())
    if wanted:
        raise _not_found()


async def _character_scope(
    session: AsyncSession, chapter_id: Optional[uuid.UUID], user: User
) -> set:
    """Return the Character.book_id values valid for a generation's chapter_id.

    Character.book_id holds a book ID or, for project plots, a Project.id.
    """
    if chapter_id is None:
        return set()
    artifact_project_id = await _first(
        session, Artifact.project_id, where=[Artifact.id == chapter_id]
    )
    project = await _first(
        session,
        Project.id,
        Project.book_id,
        where=[
            Project.id.in_({chapter_id, artifact_project_id} - {None}),
            Project.user_id == user.id,
        ],
    )
    if project is not None:
        return {project.id, project.book_id} - {None}
    book_id = await _first(session, Chapter.book_id, where=[Chapter.id == chapter_id])
    if book_id is None:
        return set()
    projects = await session.exec(
        select(Project.id).where(
            Project.book_id == book_id, Project.user_id == user.id
        )
    )
    return {book_id, *projects.all()}


async def require_continuity_reference(
    session: AsyncSession,
    reference_type: str,
    reference_id: Any,
    generation: Any,
    user: User,
) -> None:
    """Check a reference_id that matches an existing character.

    Another account's character is refused for every reference_type. For type
    'character' it must also be in the scope of the generation's project or
    book. Free-form labels and UUIDs matching no character are allowed.
    """
    character_id = _as_uuid(reference_id)
    if character_id is None:
        return
    character = await _first(
        session,
        Character.id,
        Character.user_id,
        Character.book_id,
        where=[Character.id == character_id],
    )
    if character is None:
        return
    if not _owns(character.user_id, user):
        raise _not_found()
    if reference_type == "character" and character.book_id not in (
        await _character_scope(session, generation.chapter_id, user)
    ):
        raise _not_found()
