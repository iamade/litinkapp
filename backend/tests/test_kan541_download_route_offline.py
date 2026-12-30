"""KAN-541: offline regression for the merge download route.

Released by LC 1798633052.383549 (PD 1798632171.997659): one focused offline
regression on the KAN-541 route diff. Run it only through run_offline.py inside
the network-disabled sandbox.

Offline by construction:
* The route module is loaded by file path from KAN541_ROUTE_FILE. No "app"
  package is imported: every "app.*" and "sqlmodel" name the route imports is
  satisfied by a stub registered in sys.modules.
* Storage is a key-strict stub (PSQ c21091): bytes only for the exact key asked
  for, None (miss) for anything else. It records every key requested.
* Route registration and dependency wiring are stubbed. HTTPException and
  StreamingResponse are the real FastAPI/Starlette classes, so status codes and
  header encoding behave as in the application.
* No network, database, Redis, Docker, service, credential or configuration.

KAN-140 / KAN-538 rule is exercised as preserved behaviour: the download is
counted only after the file was fetched, and a "cannot download" answer returns
403 before any storage request.
"""

import asyncio
import importlib.util
import os
import sys
import types
from urllib.parse import quote

import fastapi
import pytest
from fastapi import HTTPException

ROUTE_FILE = os.environ["KAN541_ROUTE_FILE"]
MODULE_NAME = "kan541_route_under_test"

USER_ID = "11111111-1111-1111-1111-111111111111"
MERGE_ID = "22222222-2222-2222-2222-222222222222"
VIDEO = b"\x00\x00\x00\x18ftypmp42KAN541-OFFLINE-FIXTURE"
BUCKET_URL = "http://minio.invalid:9000/litinkai/merges/2026/12/abc123.mp4"
OBJECT_KEY = "merges/2026/12/abc123.mp4"
LEGACY_STATIC = "/static/" + OBJECT_KEY
FLAT_KEY = "final_cut.mp4"  # root-level object: identical on base and diff


class KeyStrictStorage:
    """Bytes only for the exact key asked for; None (miss) otherwise."""

    def __init__(self, objects=None, error=None, trace=None):
        self.objects = dict(objects or {})
        self.error = error
        self.log = []  # every key requested, in order
        self.trace = trace  # optional shared event sequence

    async def download(self, path):
        self.log.append(path)
        if self.trace is not None:
            self.trace.append(("storage.download", path))
        if self.error is not None:
            raise self.error
        return self.objects.get(path)


class _Column:
    def __eq__(self, other):  # stand-in for a model column
        return ("eq", other)


class _Select:
    def where(self, *conditions, **kwargs):
        return self


class _Router:
    """Route registration is not under test: decorators return the endpoint."""

    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        return lambda *args, **kwargs: (lambda endpoint: endpoint)


class _Session:
    """Async session stand-in: one canned query result, commits counted."""

    def __init__(self, operation):
        self.operation = operation
        self.commits = 0

    async def exec(self, statement):
        return types.SimpleNamespace(first=lambda: self.operation)

    async def commit(self):
        self.commits += 1


@pytest.fixture
def route(monkeypatch):
    """A fresh route module from ROUTE_FILE against fresh stubs."""
    events = []  # full ordered sequence: manager calls and storage requests
    storage = KeyStrictStorage(trace=events)
    operation = types.SimpleNamespace(
        merge_status="COMPLETED", clean_file_url=None, output_file_url=None
    )
    session = _Session(operation)
    policy = {
        "check": {"can_download": True, "serve_clean": False},
        "record": {"can_download": True, "message": "fixture"},
    }

    class Manager:
        def __init__(self, session_arg):
            assert session_arg is session

        async def check_download(self, user_id, remove_watermark=False):
            events.append(("check_download", user_id, remove_watermark))
            return dict(policy["check"])

        async def check_and_record_download(self, user_id, **kwargs):
            events.append(("check_and_record_download", user_id))
            return dict(policy["record"])

    def stub(name, **attrs):
        module = types.ModuleType(name)
        module.__stub__ = True
        for key, value in attrs.items():
            setattr(module, key, value)
        sys.modules[name] = module

    placeholder = type("OfflinePlaceholder", (), {})
    merge_operation = type(
        "MergeOperation", (), {"id": _Column(), "user_id": _Column()}
    )
    stub("app")
    stub("app.merges")
    stub(
        "app.merges.schemas",
        **{
            name: placeholder
            for name in (
                "MergeManualRequest",
                "MergeManualResponse",
                "MergeStatus",
                "MergeStatusResponse",
                "MergePreviewRequest",
                "MergePreviewResponse",
                "MergeOperation",
                "MergeError",
            )
        },
    )
    stub("app.merges.models", MergeOperation=merge_operation)
    stub("app.videos")
    stub("app.videos.models", VideoGeneration=placeholder)
    stub("app.core")
    stub("app.core.database", get_session=lambda: None)
    stub("app.core.auth", get_current_active_user=lambda: None)
    stub("app.core.config", settings=placeholder)
    stub("app.core.services")
    stub("app.core.services.storage", storage_service=storage)
    stub("app.api")
    stub("app.api.services")
    stub("app.api.services.subscription", SubscriptionManager=Manager)
    stub("sqlmodel", select=lambda *models: _Select())
    stub("sqlmodel.ext")
    stub("sqlmodel.ext.asyncio")
    stub("sqlmodel.ext.asyncio.session", AsyncSession=placeholder)

    # Only wiring is replaced on the real FastAPI module; HTTPException and
    # StreamingResponse stay real. monkeypatch restores them after each test.
    monkeypatch.setattr(fastapi, "APIRouter", _Router)
    monkeypatch.setattr(fastapi, "Depends", lambda *args, **kwargs: None)
    monkeypatch.setattr(fastapi, "UploadFile", placeholder)
    monkeypatch.setattr(fastapi, "File", lambda *args, **kwargs: None)
    monkeypatch.setattr(fastapi, "Form", lambda *args, **kwargs: None)
    monkeypatch.setattr(fastapi, "BackgroundTasks", placeholder)

    spec = importlib.util.spec_from_file_location(MODULE_NAME, ROUTE_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return types.SimpleNamespace(
        download=module.download_merge_result,
        session=session,
        operation=operation,
        storage=storage,
        events=events,
        policy=policy,
    )


def _download(route, **kwargs):
    return asyncio.run(
        route.download(
            merge_id=MERGE_ID,
            session=route.session,
            current_user={"id": USER_ID},
            **kwargs,
        )
    )


async def _read_body(response):
    # Starlette wraps a synchronous body in an async iterator.
    return b"".join([chunk async for chunk in response.body_iterator])


def _body(response):
    return asyncio.run(_read_body(response))


def _disposition(response):
    return response.headers["content-disposition"]


# --- Regression: nested objects must be requested by their full key ---------
# RED on base (os.path.basename drops the object's directories).


@pytest.mark.parametrize(
    "stored_as", [BUCKET_URL, OBJECT_KEY], ids=["bucket_url", "object_key"]
)
def test_nested_object_is_requested_verbatim(route, stored_as):
    route.operation.output_file_url = stored_as
    route.storage.objects[stored_as] = VIDEO  # only the exact key exists

    response = _download(route)

    assert route.storage.log == [stored_as]
    assert response.status_code == 200
    assert _body(response) == VIDEO
    assert response.headers["content-length"] == str(len(VIDEO))
    assert response.media_type == "video/mp4"


@pytest.mark.parametrize(
    "filename",
    [
        "日本語.mp4",
        "Résumé.mp4",
        'quoted"name.mp4',
        "semi;colon.mp4",
        "with spaces.mp4",
    ],
    ids=["japanese", "accented", "quotes", "semicolons", "spaces"],
)
@pytest.mark.parametrize("url_form", ["static", "storage_url"])
def test_filename_classes_return_200_on_both_url_forms(
    route,
    filename,
    url_form,
):
    object_key = "merges/2026/12/" + filename
    if url_form == "static":
        stored_as = "/static/" + object_key
        expected_key = object_key
    else:
        stored_as = "http://minio.invalid:9000/litinkai/" + object_key
        expected_key = stored_as
    route.operation.output_file_url = stored_as
    route.storage.objects[expected_key] = VIDEO  # only the exact key exists

    response = _download(route)

    assert route.storage.log == [expected_key]
    assert response.status_code == 200
    assert _body(response) == VIDEO


def test_clean_file_url_is_also_requested_verbatim(route):
    clean_key = "merges/2026/12/clean-abc123.mp4"
    clean = "http://minio.invalid:9000/litinkai/" + clean_key
    route.policy["check"] = {"can_download": True, "serve_clean": True}
    route.operation.output_file_url = BUCKET_URL
    route.operation.clean_file_url = clean
    route.storage.objects[clean] = VIDEO

    response = _download(route, remove_watermark=True)

    assert route.storage.log == [clean]
    assert _body(response) == VIDEO


def test_missing_object_is_404_not_wrapped_as_500(route):
    route.operation.output_file_url = BUCKET_URL
    # Nothing is stored at all: the exact key is a miss.

    with pytest.raises(HTTPException) as excinfo:
        _download(route)

    assert excinfo.value.status_code == 404
    assert excinfo.value.detail == "File not found in storage"
    assert route.storage.log == [BUCKET_URL]


# --- Regression: Content-Disposition must be ASCII-safe with RFC 5987 -------
# RED on base. The basename is stored as a second exact key so that base also
# reaches the header code; the failure on base is then about the header alone.


def test_non_latin_filename_uses_ascii_fallback_and_rfc5987(route):
    key = "merges/2026/12/合并视频.mp4"
    route.operation.output_file_url = key
    route.storage.objects[key] = VIDEO
    route.storage.objects[os.path.basename(key)] = VIDEO

    response = _download(route)

    assert _disposition(response) == (
        'attachment; filename="merge_' + MERGE_ID + '.mp4"; '
        "filename*=UTF-8''" + quote("合并视频.mp4", safe="")
    )


def test_latin_filename_is_transliterated_and_percent_encoded(route):
    key = "merges/2026/12/Résumé final.mp4"
    route.operation.output_file_url = key
    route.storage.objects[key] = VIDEO
    route.storage.objects[os.path.basename(key)] = VIDEO

    response = _download(route)

    assert _disposition(response) == (
        'attachment; filename="Resume final.mp4"; '
        "filename*=UTF-8''" + quote("Résumé final.mp4", safe="")
    )


def test_header_injection_characters_are_removed(route):
    key = 'merges/2026/12/evil"\r\nX-Injected: 1.mp4'
    route.operation.output_file_url = key
    route.storage.objects[key] = VIDEO
    route.storage.objects[os.path.basename(key)] = VIDEO

    response = _download(route)

    header = _disposition(response)
    assert "\r" not in header
    assert "\n" not in header
    assert (
        header.split("; filename*=")[0]
        == 'attachment; filename="evil___X-Injected: 1.mp4"'
    )


# --- Preserved behaviour: GREEN on base and on the diff ---------------------


def test_plain_ascii_filename_is_kept(route):
    route.operation.output_file_url = FLAT_KEY
    route.storage.objects[FLAT_KEY] = VIDEO

    response = _download(route)

    assert route.storage.log == [FLAT_KEY]
    assert "final_cut.mp4" in _disposition(response)


def test_legacy_static_prefix_is_still_stripped(route):
    route.operation.output_file_url = LEGACY_STATIC
    route.storage.objects[OBJECT_KEY] = VIDEO

    response = _download(route)

    assert response.status_code == 200
    assert route.storage.log == [OBJECT_KEY]
    assert _body(response) == VIDEO


def test_storage_error_is_still_500(route):
    route.operation.output_file_url = FLAT_KEY
    route.storage.error = RuntimeError("offline fixture: storage unavailable")

    with pytest.raises(HTTPException) as excinfo:
        _download(route)

    assert excinfo.value.status_code == 500
    assert excinfo.value.detail == "Failed to download file from storage"


def test_not_downloadable_is_403_before_any_storage_request(route):
    route.policy["check"] = {
        "can_download": False,
        "serve_clean": False,
        "message": "fixture: tier may not download",
    }

    with pytest.raises(HTTPException) as excinfo:
        _download(route)

    assert excinfo.value.status_code == 403
    assert excinfo.value.detail == "fixture: tier may not download"
    assert route.storage.log == []
    assert [event[0] for event in route.events] == ["check_download"]


def test_download_is_counted_only_after_the_file_was_fetched(route):
    route.operation.output_file_url = FLAT_KEY
    route.storage.objects[FLAT_KEY] = VIDEO

    response = _download(route)

    assert response.status_code == 200
    assert [event[0] for event in route.events] == [
        "check_download",
        "storage.download",
        "check_and_record_download",
    ]


def test_storage_stub_is_key_strict():
    storage = KeyStrictStorage({OBJECT_KEY: VIDEO})

    assert asyncio.run(storage.download(OBJECT_KEY)) == VIDEO
    assert asyncio.run(storage.download("abc123.mp4")) is None  # basename
    assert asyncio.run(storage.download(BUCKET_URL)) is None  # full URL
    assert asyncio.run(storage.download("/" + OBJECT_KEY)) is None  # slash
    assert asyncio.run(storage.download(OBJECT_KEY.upper())) is None  # case
    assert asyncio.run(storage.download(FLAT_KEY)) is None  # other object
