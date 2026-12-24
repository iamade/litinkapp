"""KAN-542: ownership checks on the production-bible and cinematic-gate routes.

HTTP goes through the real app and the REAL ownership queries run against an
in-memory sqlite database seeded with two synthetic accounts.

SERVICE STUBS: the route tests replace every service method with a recording
stub that writes a marker row. Owner tests therefore show that an owner passes
the ownership checks and reaches the service. They do NOT show that saving
works: ProductionBible, VoiceCasting and DialogueManifest in
app/videos/models.py do not match migration kan439_production_bible_continuity
(a separate, pre-existing defect that is not fixed here).

The create_manifest tests call the real method, but on sqlite tables generated
from the models without types or NOT NULL constraints, so they prove the
de-duplication logic and not PostgreSQL persistence.
"""

import os
import uuid
from types import SimpleNamespace

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.routes.ai import cinematic_gates, production_bible
from app.auth.models import User
from app.books.models import Chapter
from app.core.auth import get_current_active_user
from app.core.database import get_session
from app.core.services.production_bible_service import DialogueManifestService
from app.main import app
from app.plots.models import Character
from app.projects.models import Artifact, Project
from app.videos import models as vm

pytestmark = pytest.mark.asyncio

OWNER = uuid.UUID("a1111111-1111-4111-8111-111111111111")
OTHER = uuid.UUID("b2222222-2222-4222-8222-222222222222")
NOT_FOUND = {"detail": "Not found"}
BIBLE = "/api/v1/ai/production-bible"
GATES = "/api/v1/ai/cinematic-gates"

TABLES = [
    model.__table__
    for model in (
        Project, Artifact, Chapter, Character, vm.VideoGeneration,
        vm.AudioGeneration, vm.ImageGeneration, vm.VideoSegment,
        vm.SequenceUnit, vm.LineTracking, vm.ShotDiversityReport,
        vm.DialogueManifest,
    )
]


class _Blank:
    """Service result whose every field is None (serializers accept that)."""

    def __getattr__(self, name):
        return None


def _unit():
    return {"id": uuid.uuid4(), "video_generation_id": uuid.uuid4(),
            "unit_type": "scene", "unit_order": 1, "title": "t"}


def _reference():
    return {"id": uuid.uuid4(), "video_generation_id": uuid.uuid4(),
            "reference_type": "prop", "reference_id": "coat"}


STUBS = [
    (production_bible.production_bible_service, {
        "create_bible": _Blank, "get_active_bible": _Blank,
        "get_bible_by_version": _Blank, "update_bible": _Blank,
        "list_bible_versions": list,
    }),
    (production_bible.voice_casting_service, {
        "cast_voice": _Blank, "bulk_cast": list, "get_casting": _Blank,
        "list_castings": list, "update_casting": _Blank,
    }),
    (production_bible.dialogue_manifest_service, {
        "create_manifest": _Blank, "list_manifests": list,
        "get_manifest": _Blank, "link_audio": _Blank, "link_subtitle": _Blank,
        "link_lip_sync": _Blank, "link_merge_output": _Blank,
        "finalize_manifest": _Blank, "preserve_scene_state": _Blank,
        "get_previous_frame": dict,
    }),
    (cinematic_gates._gate_service, {
        "create_sequence_units": list, "get_sequence_units": list,
        "update_sequence_unit": _unit, "get_full_line_tracking": list,
        "track_line_through_pipeline": dict,
        "validate_episode_structure": lambda: {
            "valid": True, "missing": [], "out_of_order": [], "duplicates": []},
    }),
    (cinematic_gates._diversity_service, {
        "analyze_shots": lambda: {"report_id": "r"}, "get_report": dict,
        "mark_intentional_motif": dict,
    }),
    (cinematic_gates._continuity_service, {
        "create_reference": _reference, "get_references": list,
        "run_adjacent_shot_qa": dict, "validate_track_consistency": dict,
    }),
]


class World:
    """One test's database, HTTP client and recorded service calls."""

    def __init__(self, engine):
        self.engine = engine
        self.sessions = async_sessionmaker(
            engine, expire_on_commit=False, class_=AsyncSession
        )
        self.calls = []

    async def seed(self, model, **values):
        values.setdefault("id", uuid.uuid4())
        row = {k: v.hex if isinstance(v, uuid.UUID) else v
               for k, v in values.items()}
        columns = ", ".join(f'"{k}"' for k in row)
        binds = ", ".join(f":{k}" for k in row)
        async with self.engine.begin() as conn:
            await conn.execute(text(
                f"INSERT INTO {model.__tablename__} ({columns}) VALUES ({binds})"
            ), row)
        return values["id"]

    async def snapshot(self):
        names = [t.name for t in TABLES] + ["service_marker"]
        async with self.engine.connect() as conn:
            return {n: [tuple(r) for r in await conn.execute(
                text(f"SELECT * FROM {n} ORDER BY rowid"))] for n in names}

    async def account(self, user_id):
        """Seed a full set of related records and return their IDs."""
        ids = SimpleNamespace(user=user_id)
        ids.project = await self.seed(Project, user_id=user_id, title="p")
        ids.vg = await self.generation(user_id, ids.project)
        ids.unit = await self.seed(vm.SequenceUnit, video_generation_id=ids.vg)
        ids.line = await self.seed(
            vm.LineTracking, sequence_unit_id=ids.unit, video_generation_id=ids.vg)
        ids.report = await self.seed(
            vm.ShotDiversityReport, video_generation_id=ids.vg)
        ids.segment = await self.seed(vm.VideoSegment, video_generation_id=ids.vg)
        ids.image = await self.seed(vm.ImageGeneration, video_generation_id=ids.vg)
        ids.manifest = await self.seed(
            vm.DialogueManifest, project_id=ids.project,
            video_generation_id=ids.vg, content_hash=uuid.uuid4().hex)
        ids.character = await self.seed(
            Character, user_id=user_id, book_id=ids.project, name="Ada")
        return ids

    async def generation(self, user_id, chapter_id):
        return await self.seed(
            vm.VideoGeneration, user_id=user_id, chapter_id=chapter_id)

    async def request(self, user_id, method, url, body=None):
        app.dependency_overrides[get_current_active_user] = lambda: User(
            id=user_id, email=f"{user_id}@example.test", is_active=True)
        return await self.raw(method, url, body)

    async def raw(self, method, url, body=None):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.request(method, url, json=body)

    async def allowed(self, method, url, body=None, user=OWNER):
        self.calls.clear()
        response = await self.request(user, method, url, body)
        assert response.status_code == 200, response.text
        assert self.calls, "service was not reached"

    async def denied(self, method, url, body=None, user=OWNER):
        self.calls.clear()
        before = await self.snapshot()
        response = await self.request(user, method, url, body)
        assert response.status_code == 404, response.text
        assert response.json() == NOT_FOUND
        assert self.calls == []
        assert await self.snapshot() == before


@pytest_asyncio.fixture
async def world(monkeypatch):
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        for table in TABLES:
            # Untyped columns: a "UUID" column type gets numeric affinity in
            # sqlite, which could rewrite an all-digit hex value.
            columns = ", ".join(
                f'"{c.name}"' + (" UNIQUE" if c.unique or c.primary_key else "")
                for c in table.columns)
            await conn.execute(text(f"CREATE TABLE {table.name} ({columns})"))
        await conn.execute(text("CREATE TABLE service_marker (method)"))
    w = World(engine)

    def stub(name, result):
        async def _stub(*args, **kwargs):
            w.calls.append((name, args, kwargs))
            async with engine.begin() as conn:
                await conn.execute(
                    text("INSERT INTO service_marker VALUES (:m)"), {"m": name})
            return result()
        return _stub

    for service, methods in STUBS:
        for name, result in methods.items():
            assert hasattr(service, name), name
            monkeypatch.setattr(service, name, stub(name, result))

    async def _session():
        async with w.sessions() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_session, _session)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, None)
    w.mine = await w.account(OWNER)
    w.theirs = await w.account(OTHER)
    yield w
    await engine.dispose()


# ---------------------------------------------------------------------------
# All 31 routes: (method, route path, JSON body or None). "$name" in a path
# value or body is replaced by that account's seeded ID.
# ---------------------------------------------------------------------------

_P = {"project_id": "$project"}
_M = {"manifest_id": "$manifest"}

BIBLE_ROUTES = [
    ("POST", "/bible", _P),
    ("GET", "/bible/{project_id}", None),
    ("PUT", "/bible/{project_id}", {}),
    ("GET", "/bible/{project_id}/versions", None),
    ("POST", "/voice-casting", {**_P, "character_name": "Ada"}),
    ("POST", "/voice-casting/bulk", {**_P, "character_names": ["Ada"]}),
    ("GET", "/voice-casting/{project_id}", None),
    ("PUT", "/voice-casting/{project_id}/{character_name}", {}),
    ("POST", "/dialogue-manifest",
     {**_P, "scene_id": "s1", "speaker": "Ada", "manifest_text": "Hi"}),
    ("GET", "/dialogue-manifest/{project_id}", None),
    ("GET", "/dialogue-manifest/{project_id}/{manifest_id}", None),
    ("POST", "/dialogue-manifest/link-audio", {**_M, "audio_url": "u"}),
    ("POST", "/dialogue-manifest/link-subtitle", {**_M, "subtitle_url": "u"}),
    ("POST", "/dialogue-manifest/link-lipsync", {**_M, "lip_sync_url": "u"}),
    ("POST", "/dialogue-manifest/link-merge", {**_M, "merge_output_url": "u"}),
    ("POST", "/dialogue-manifest/finalize/{manifest_id}", None),
    ("POST", "/dialogue-manifest/preserve-scene-state",
     {**_P, "scene_id": "s1", "scene_state": {}}),
    ("GET", "/dialogue-manifest/previous-frame/{project_id}/{scene_id}", None),
]
GATE_ROUTES = [
    ("POST", "/{vg_id}/sequence-units",
     {"units": [{"unit_type": "scene", "unit_order": 1, "title": "t"}]}),
    ("GET", "/{vg_id}/sequence-units", None),
    ("PATCH", "/sequence-units/{unit_id}", {"title": "t"}),
    ("GET", "/{vg_id}/line-tracking", None),
    ("PATCH", "/line-tracking/{line_id}", {"status": "placed"}),
    ("POST", "/{vg_id}/shot-diversity/analyze", None),
    ("GET", "/{vg_id}/shot-diversity", None),
    ("PATCH", "/shot-diversity/{report_id}/motif",
     {"shot_id": "$segment", "reason": "r"}),
    ("POST", "/{vg_id}/continuity-references",
     {"reference_type": "prop", "reference_id": "coat", "reference_data": {}}),
    ("GET", "/{vg_id}/continuity-references", None),
    ("POST", "/{vg_id}/adjacent-shot-qa", None),
    ("GET", "/{vg_id}/track-consistency", None),
    ("GET", "/{vg_id}/gate-status", None),
]
ROUTES = [(BIBLE, *r) for r in BIBLE_ROUTES] + [(GATES, *r) for r in GATE_ROUTES]
every_route = pytest.mark.parametrize(
    "route", ROUTES, ids=[f"{r[1]} {r[2]}" for r in ROUTES])

ID_NAMES = ("project", "vg", "unit", "line", "report", "segment", "manifest")


def _all_ids(value):
    """IDs where every record ID is replaced by one value or a fresh UUID."""
    return SimpleNamespace(**{n: value or uuid.uuid4() for n in ID_NAMES})


def _build(route, ids):
    base, method, path, body = route
    for name in ("project", "vg", "unit", "line", "report", "manifest"):
        path = path.replace("{%s_id}" % name, str(getattr(ids, name)))
    path = path.replace("{character_name}", "Ada").replace("{scene_id}", "s1")
    if body is not None:
        body = {k: str(getattr(ids, v[1:]))
                if isinstance(v, str) and v.startswith("$") else v
                for k, v in body.items()}
    return method, base + path, body


def _registered(routes, prefix):
    return {(m, r.path[len(prefix):]) for r in routes
            if getattr(r, "path", "").startswith(prefix)
            for m in r.methods - {"HEAD"}}


async def test_table_lists_every_registered_route():
    bible = {(m, p) for m, p, _ in BIBLE_ROUTES}
    gates = {(m, p) for m, p, _ in GATE_ROUTES}
    assert (len(bible), len(gates)) == (18, 13)
    assert _registered(
        production_bible.router.routes, "/production-bible") == bible
    assert _registered(cinematic_gates.router.routes, "") == gates
    # The app serves the same set under the URLs these tests call.
    assert _registered(app.routes, BIBLE) == bible
    assert _registered(app.routes, GATES) == gates


@every_route
async def test_owner_reaches_the_service(world, route):
    await world.allowed(*_build(route, world.mine))
    markers = (await world.snapshot())["service_marker"]
    assert [m[0] for m in markers] == [c[0] for c in world.calls]


@every_route
async def test_other_account_is_denied(world, route):
    await world.denied(*_build(route, world.mine), user=OTHER)
    await world.denied(*_build(route, world.theirs), user=OWNER)


@every_route
async def test_missing_id_looks_the_same_as_a_foreign_id(world, route):
    # denied() asserts the same status and body as for a foreign record.
    await world.denied(*_build(route, _all_ids(None)))


@every_route
async def test_malformed_id_is_refused(world, route):
    request = _build(route, _all_ids("not-a-uuid"))
    if route[0] == GATES:
        await world.denied(*request)
        return
    before = await world.snapshot()
    response = await world.request(OWNER, *request)
    assert response.status_code == 422, response.text
    assert world.calls == []
    assert await world.snapshot() == before


@every_route
async def test_unauthenticated_request_is_refused(world, route):
    app.dependency_overrides.pop(get_current_active_user)
    before = await world.snapshot()
    response = await world.raw(*_build(route, world.mine))
    assert response.status_code in (401, 403), response.text
    assert world.calls == []
    assert await world.snapshot() == before


async def test_gate_ids_reach_the_service_in_canonical_form(world):
    await world.allowed("GET", f"{GATES}/{{{world.mine.vg}}}/sequence-units")
    assert world.calls[0][1][0] == str(world.mine.vg)


async def test_null_owner_is_denied(world):
    project = await world.seed(Project, user_id=None, title="p")
    vg = await world.generation(None, project)
    await world.denied("GET", f"{BIBLE}/bible/{project}")
    await world.denied("GET", f"{GATES}/{vg}/gate-status")


# ---------------------------------------------------------------------------
# Related IDs
# ---------------------------------------------------------------------------


def _manifest_requests(project, vg):
    """The two routes that accept a generation alongside a project."""
    return [
        ("POST", f"{BIBLE}/dialogue-manifest",
         {"project_id": str(project), "scene_id": "s1", "speaker": "Ada",
          "manifest_text": "Hi", "video_generation_id": str(vg)}),
        ("GET", f"{BIBLE}/dialogue-manifest/{project}?video_generation_id={vg}",
         None),
    ]


@pytest.mark.parametrize("form", ["project", "artifact", "book chapter"])
async def test_generation_linked_to_the_project_is_allowed(world, form):
    book = uuid.uuid4()
    project = await world.seed(Project, user_id=OWNER, title="p", book_id=book)
    chapter = {
        "project": project,
        "artifact": await world.seed(Artifact, project_id=project),
        "book chapter": await world.seed(Chapter, book_id=book),
    }[form]
    vg = await world.generation(OWNER, chapter)
    for request in _manifest_requests(project, vg):
        await world.allowed(*request)
    # The same user's other project does not contain this generation.
    for request in _manifest_requests(world.mine.project, vg):
        await world.denied(*request)


async def test_generation_not_linked_to_the_project_is_denied(world):
    unlinked = await world.generation(OWNER, uuid.uuid4())
    # Owned by someone else, even though it points at the caller's project.
    foreign = await world.generation(OTHER, world.mine.project)
    for vg in (unlinked, foreign, world.theirs.vg, uuid.uuid4()):
        for request in _manifest_requests(world.mine.project, vg):
            await world.denied(*request)


async def test_manifest_must_belong_to_the_project_in_the_path(world):
    second = await world.seed(Project, user_id=OWNER, title="second")
    url = f"{BIBLE}/dialogue-manifest"
    await world.denied("GET", f"{url}/{second}/{world.mine.manifest}")
    await world.denied(
        "GET", f"{url}/{world.mine.project}/{world.theirs.manifest}")


async def test_line_whose_unit_is_in_another_generation_is_denied(world):
    mine = world.mine
    second_vg = await world.generation(OWNER, mine.project)
    for unit, vg in [
        (mine.unit, second_vg),
        (world.theirs.unit, mine.vg),
        (mine.unit, world.theirs.vg),
        (uuid.uuid4(), mine.vg),
    ]:
        line = await world.seed(
            vm.LineTracking, sequence_unit_id=unit, video_generation_id=vg)
        await world.denied(
            "PATCH", f"{GATES}/line-tracking/{line}", {"status": "placed"})


def _link_audio(manifest, audio):
    return ("POST", f"{BIBLE}/dialogue-manifest/link-audio",
            {"manifest_id": str(manifest), "audio_url": "u",
             "audio_generation_id": str(audio)})


async def test_link_audio_accepts_audio_that_belongs_with_the_manifest(world):
    mine = world.mine
    loose = await world.seed(
        vm.DialogueManifest, project_id=mine.project, content_hash="loose")
    artifact = await world.seed(Artifact, project_id=mine.project)
    same_vg = await world.seed(
        vm.AudioGeneration, user_id=OWNER, video_generation_id=mine.vg)
    owner_from_vg = await world.seed(
        vm.AudioGeneration, user_id=None, video_generation_id=mine.vg)
    by_chapter = await world.seed(
        vm.AudioGeneration, user_id=OWNER, chapter_id=artifact)
    for manifest in (mine.manifest, loose):
        for audio in (same_vg, owner_from_vg, by_chapter):
            await world.allowed(*_link_audio(manifest, audio))


async def test_link_audio_rejects_foreign_or_unrelated_audio(world):
    mine, theirs = world.mine, world.theirs
    loose = await world.seed(
        vm.DialogueManifest, project_id=mine.project, content_hash="loose")
    second = await world.seed(Project, user_id=OWNER, title="second")
    second_vg = await world.generation(OWNER, second)
    audio = [
        {"user_id": OTHER, "video_generation_id": theirs.vg},
        {"user_id": OTHER, "video_generation_id": mine.vg},
        {"user_id": OWNER, "video_generation_id": theirs.vg},
        {"user_id": None, "video_generation_id": theirs.vg},
        {"user_id": None, "chapter_id": mine.project},
        {"user_id": OWNER, "video_generation_id": second_vg},
        {"user_id": OWNER, "chapter_id": second},
        {"user_id": OWNER},
    ]
    ids = [await world.seed(vm.AudioGeneration, **a) for a in audio]
    for manifest in (mine.manifest, loose):
        for audio_id in ids + [uuid.uuid4()]:
            await world.denied(*_link_audio(manifest, audio_id))


async def test_motif_shot_must_be_a_segment_of_the_reports_generation(world):
    mine = world.mine
    url = f"{GATES}/shot-diversity/{mine.report}/motif"
    await world.allowed(
        "PATCH", url, {"shot_id": mine.segment.hex, "reason": "r"})
    assert world.calls[0][1][:2] == (str(mine.report), str(mine.segment))
    second_vg = await world.generation(OWNER, mine.project)
    sibling = await world.seed(vm.VideoSegment, video_generation_id=second_vg)
    for shot in (world.theirs.segment, sibling, mine.image, uuid.uuid4(), "shot-1"):
        await world.denied("PATCH", url, {"shot_id": str(shot), "reason": "r"})


async def test_line_and_continuity_shot_ids(world):
    mine = world.mine
    second_vg = await world.generation(OWNER, mine.project)
    sibling = await world.seed(vm.VideoSegment, video_generation_id=second_vg)

    def requests(shot):
        return [
            ("PATCH", f"{GATES}/line-tracking/{mine.line}",
             {"status": "placed", "shot_id": str(shot)}),
            ("POST", f"{GATES}/{mine.vg}/continuity-references",
             {"reference_type": "prop", "reference_id": "coat",
              "reference_data": {}, "shot_ids": ["shot-1", str(shot)]}),
        ]

    for shot in ("shot-2", mine.segment, mine.image):
        for request in requests(shot):
            await world.allowed(*request)
    for shot in (world.theirs.segment, world.theirs.image, sibling, uuid.uuid4()):
        for request in requests(shot):
            await world.denied(*request)


def _reference_request(vg, reference, reference_type="character"):
    return ("POST", f"{GATES}/{vg}/continuity-references",
            {"reference_type": reference_type, "reference_id": str(reference),
             "reference_data": {}})


async def _character(world, book_id, user=OWNER):
    return await world.seed(Character, user_id=user, book_id=book_id, name="Bo")


async def test_continuity_reference_id(world):
    for reference in ("ada", world.mine.character, uuid.uuid4()):
        await world.allowed(*_reference_request(world.mine.vg, reference))
    for reference_type in ("character", "world", "prop", "location"):
        await world.denied(*_reference_request(
            world.mine.vg, world.theirs.character, reference_type))


@pytest.mark.parametrize("form", ["project", "artifact", "book chapter"])
async def test_character_must_be_in_the_generations_scope(world, form):
    book, other_book = uuid.uuid4(), uuid.uuid4()
    project = await world.seed(Project, user_id=OWNER, title="p", book_id=book)
    foreign_project = await world.seed(
        Project, user_id=OTHER, title="p", book_id=book)
    vg = await world.generation(OWNER, {
        "project": project,
        "artifact": await world.seed(Artifact, project_id=project),
        "book chapter": await world.seed(Chapter, book_id=book),
    }[form])

    for book_id in (project, book):
        character = await _character(world, book_id)
        await world.allowed(*_reference_request(vg, character))

    # The caller's own characters, but from elsewhere.
    for book_id in (world.mine.project, other_book, foreign_project, None):
        character = await _character(world, book_id)
        await world.denied(*_reference_request(vg, character))
        await world.allowed(*_reference_request(vg, character, "prop"))

    # Another account's character stays refused even when its scope matches.
    for book_id in (project, book):
        character = await _character(world, book_id, user=OTHER)
        for reference_type in ("character", "prop"):
            await world.denied(*_reference_request(vg, character, reference_type))


async def test_character_is_denied_when_the_scope_is_unresolvable(world):
    foreign_artifact = await world.seed(
        Artifact, project_id=world.theirs.project)
    bookless = await world.seed(Chapter, book_id=None)
    characters = [world.mine.character, await _character(world, None),
                  await _character(world, world.theirs.project)]
    for chapter in (None, uuid.uuid4(), world.theirs.project,
                    foreign_artifact, bookless):
        vg = await world.generation(OWNER, chapter)
        for character in characters:
            await world.denied(*_reference_request(vg, character))
        await world.allowed(*_reference_request(vg, "ada"))


# ---------------------------------------------------------------------------
# finalize 404, and create_manifest de-duplication with the real method
# ---------------------------------------------------------------------------


async def test_finalize_keeps_its_own_404(world, monkeypatch):
    async def _none(*args, **kwargs):
        return None

    monkeypatch.setattr(
        production_bible.dialogue_manifest_service, "finalize_manifest", _none)
    response = await world.request(
        OWNER, "POST",
        f"{BIBLE}/dialogue-manifest/finalize/{world.mine.manifest}")
    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "Dialogue manifest not found"}


LINE = {"scene_id": "s1", "speaker": "Ada", "manifest_text": "Hello"}


async def _create(world, project):
    # A fresh instance: the stubs patch only the singleton the routes use.
    async with world.sessions() as session:
        return await DialogueManifestService().create_manifest(
            session, project_id=project, **LINE)


async def _manifest_count(world):
    return len((await world.snapshot())["dialogue_manifests"])


async def test_same_line_in_two_projects_creates_two_manifests(world):
    before = await _manifest_count(world)
    mine = await _create(world, world.mine.project)
    theirs = await _create(world, world.theirs.project)
    assert mine.id != theirs.id
    assert mine.content_hash != theirs.content_hash
    assert (mine.project_id, theirs.project_id) == (
        world.mine.project, world.theirs.project)
    assert await _manifest_count(world) == before + 2


async def test_repeating_a_line_returns_the_existing_manifest(world):
    first = await _create(world, world.mine.project)
    count = await _manifest_count(world)
    assert (await _create(world, world.mine.project)).id == first.id
    assert await _manifest_count(world) == count


async def test_legacy_hash_matches_only_within_its_own_project(world):
    legacy = DialogueManifestService._compute_content_hash(**LINE)
    old = await world.seed(
        vm.DialogueManifest, project_id=world.mine.project,
        content_hash=legacy, **{"scene_id": "s1", "speaker": "Ada", "text": "Hello"})
    count = await _manifest_count(world)
    assert (await _create(world, world.mine.project)).id == old
    assert await _manifest_count(world) == count

    other = await _create(world, world.theirs.project)
    assert other.id != old
    assert other.project_id == world.theirs.project
    assert await _manifest_count(world) == count + 1
