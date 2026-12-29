"""KAN-545: every scripted speech line must reach the finished video.

The old merge task started all of a scene's audio at the same instant, cut at the
shorter of video and audio, fell back to the raw clip when a scene failed, and
reported the video as completed; it also never wrote a MergeOperation, so the
KAN-140 download route could not serve the result, and one-clip videos skipped
the watermark step. These tests pin the new behaviour: speech lines are joined in
line_number order, missing speech blocks the video and names every affected
scene, the last frame is held when speech is longer than its clip, and the merge
record plus watermark path run for one clip as well as many.

Two layers:
  * unit tests with ffmpeg/uploads faked (fast, no media);
  * real-ffmpeg tests that build synthetic clips and sine-tone speech and check
    order and durations, skipped only when ffmpeg is absent.
"""

import math
import os
import shutil
import struct
import subprocess
import uuid as uuid_lib
import wave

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

from app.tasks import merge_tasks as mt


FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="ffmpeg/ffprobe not installed")

PASS_THROUGH = 'the quick brown fox jumps over the lazy dog'


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _line(scene, line_number, url, status="completed", order=None):
    """One speech line entry as collect_scene_speech builds it."""
    return {
        "audio_url": url,
        "text": PASS_THROUGH,
        "line_number": line_number,
        "sequence_order": order if order is not None else line_number,
        "speaker": "narrator",
        "missing": bool(not url or status != "completed"),
        "status": status,
        "source": "audio_generations",
    }


def _clip(scene_number, url, shot_index=0):
    return {
        "scene_id": f"scene_{scene_number}",
        "scene_number": scene_number,
        "shot_index": shot_index,
        "video_url": url,
        "duration": 5.0,
    }


def _run(cmd, cwd=None):
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if result.returncode != 0:
        raise AssertionError(f"command failed: {' '.join(cmd)}\n{result.stderr[-1500:]}")
    return result


def _make_clip(path, seconds=3.0, size="320x180", colour="red", audio=True):
    cmd = [FFMPEG, "-y", "-f", "lavfi", "-i", f"color=c={colour}:s={size}:r=25:d={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=220:duration={seconds}"]
        cmd += ["-map", "0:v", "-map", "1:a", "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", path]
    _run(cmd)
    return path


def _make_tone(path, seconds, frequency):
    _run([FFMPEG, "-y", "-f", "lavfi", "-i", f"sine=frequency={frequency}:duration={seconds}",
          "-c:a", "pcm_s16le", path])
    return path


def _duration(path):
    return float(mt.probe_media_duration(path))


def _decode_pcm(path, sample_rate=8000):
    result = subprocess.run(
        [FFMPEG, "-v", "error", "-i", path, "-ac", "1", "-ar", str(sample_rate),
         "-f", "s16le", "-"],
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr[-800:]
    raw = result.stdout
    return struct.unpack("<" + "h" * (len(raw) // 2), raw)


def _dominant_hz(samples, sample_rate=8000):
    """Goertzel-style scan: return the loudest frequency among the tones we use."""
    if not samples:
        return None
    best_hz, best_power = None, -1.0
    n = len(samples)
    for hz in (440, 880, 1320):
        omega = 2.0 * math.pi * hz / sample_rate
        coeff = 2.0 * math.cos(omega)
        s_prev = s_prev2 = 0.0
        for value in samples:
            s = value + coeff * s_prev - s_prev2
            s_prev2, s_prev = s_prev, s
        power = s_prev2 * s_prev2 + s_prev * s_prev - coeff * s_prev * s_prev2
        if power > best_power:
            best_hz, best_power = hz, power
    return best_hz


def _window(samples, start_s, end_s, sample_rate=8000):
    return samples[int(start_s * sample_rate):int(end_s * sample_rate)]


# ---------------------------------------------------------------------------
# 1. scene normalisation and line order (pure python)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "value,expected",
    [("scene_1", 1), ("scene_1.1", 1), (1, 1), ("1", 1), (1.0, 1),
     ("Scene 7", 7), (None, None), ("", None), ("scene", None), (0, None), (-2, None)],
)
def test_normalize_scene_number(value, expected):
    assert mt.normalize_scene_number(value) == expected


def test_speech_lines_sorted_by_line_number_then_sequence_order():
    lines = [
        _line(1, 3, "c.wav", order=1),
        _line(1, 1, "a.wav", order=2),
        _line(1, 1, "a2.wav", order=1),
        _line(1, 2, "b.wav"),
    ]
    ordered = sorted(lines, key=mt._speech_sort_key)
    assert [item["audio_url"] for item in ordered] == ["a2.wav", "a.wav", "b.wav", "c.wav"]


# ---------------------------------------------------------------------------
# 4 / 7. pre-flight refuses a video and names every affected scene
# ---------------------------------------------------------------------------

def test_preflight_lists_every_affected_scene_and_ignores_silent_scenes():
    clips = [_clip(1, "s1.mp4"), _clip(2, "s2.mp4"), _clip(4, "s4.mp4")]
    speech = {
        1: [_line(1, 1, "l1.wav"), _line(1, 2, "l2.wav")],
        2: [_line(2, 1, "l1.wav"), _line(2, 2, None, status="failed"), _line(2, 3, None)],
        3: [_line(3, 1, None, status="failed")],          # scene has speech but no clip
        4: [],                                            # no scripted speech: never a failure
        5: [_line(5, 1, None)],                           # speech for a scene with no clip
    }
    failures = mt.preflight_check_scenes(clips, speech)
    joined = " | ".join(failures)
    assert "scene_2 (2/3 lines missing)" in joined
    assert "scene_3 (no clip)" in joined
    assert "scene_5 (no clip)" in joined
    assert "scene_1" not in joined
    assert "scene_4" not in joined


def test_preflight_passes_when_all_speech_present():
    clips = [_clip(1, "s1.mp4")]
    speech = {1: [_line(1, 1, "a.wav"), _line(1, 2, "b.wav")]}
    assert mt.preflight_check_scenes(clips, speech) == []


@pytest.mark.asyncio
async def test_missing_speech_blocks_merge_and_names_scenes(monkeypatch):
    scene_videos = [_clip(1, "s1.mp4"), _clip(2, "s2.mp4"), _clip(3, "s3.mp4")]
    speech = {
        1: [_line(1, 1, "ok.wav")],
        2: [_line(2, 1, None, status="failed")],
        3: [_line(3, 1, "ok.wav"), _line(3, 2, None, status="processing")],
    }
    async def fake_collect(session, video_gen):
        return speech

    monkeypatch.setattr(mt, "collect_scene_speech", fake_collect)

    # merge_audio_video_scenes must refuse before doing any ffmpeg work.
    with pytest.raises(mt.MissingSpeechError) as excinfo:
        await mt.merge_audio_video_scenes("gen-1", scene_videos, {}, watermark=False, speech=speech)
    message = str(excinfo.value)
    assert "scene_2" in message and "scene_3" in message
    assert "scene_1" not in message


# ---------------------------------------------------------------------------
# 6. lip-sync-only failure keeps the video and names the scene
# ---------------------------------------------------------------------------

class _Gen:
    def __init__(self, lipsync):
        self.lipsync_data = lipsync


def test_lipsync_warning_only_for_complete_speech_scenes():
    speech = {1: [_line(1, 1, "a.wav")], 2: [_line(2, 1, "b.wav")], 3: [_line(3, 1, "c.wav")]}
    gen = _Gen({"lip_synced_scenes": [
        {"scene_id": "scene_1", "has_lipsync": True},
        {"scene_id": "scene_2", "has_lipsync": False},
        {"scene_id": "scene_3", "has_lipsync": False},
    ]})
    speech[3][0]["missing"] = True  # scene 3 is a missing-speech scene, so not a warning
    assert mt.collect_lipsync_warnings(gen, speech) == ["scene_2"]


def test_lipsync_warnings_empty_without_lipsync_data():
    assert mt.collect_lipsync_warnings(_Gen({}), {1: [_line(1, 1, "a.wav")]}) == []
    assert mt.collect_lipsync_warnings(_Gen(None), {}) == []


# ---------------------------------------------------------------------------
# 2 / 3. real ffmpeg: order, held last frame, multi-clip scene
# ---------------------------------------------------------------------------

@needs_ffmpeg
@pytest.mark.asyncio
async def test_speech_longer_than_clip_holds_last_frame(tmp_path):
    clip = _make_clip(str(tmp_path / "clip.mp4"), seconds=2.0)
    speech = _make_tone(str(tmp_path / "speech.wav"), seconds=4.0, frequency=880)
    out = str(tmp_path / "merged.mp4")

    await mt.merge_scene_with_speech(clip, speech, out, "testrun")

    merged = _duration(out)
    assert merged >= 3.9, f"speech was cut: {merged:.2f}s"
    assert merged <= 4.6, f"held too long: {merged:.2f}s"
    # the tone must still be audible at the end (held frame, speech not truncated)
    tail = _window(_decode_pcm(out), 3.4, 3.9)
    assert _dominant_hz(tail) == 880, "speech is not audible at the end of the held scene"


@needs_ffmpeg
@pytest.mark.asyncio
async def test_speech_shorter_than_clip_keeps_clip_length(tmp_path):
    clip = _make_clip(str(tmp_path / "clip.mp4"), seconds=3.0)
    speech = _make_tone(str(tmp_path / "speech.wav"), seconds=1.0, frequency=440)
    out = str(tmp_path / "merged.mp4")

    await mt.merge_scene_with_speech(clip, speech, out, "testrun")

    merged = _duration(out)
    assert 2.8 <= merged <= 3.3, f"clip length changed: {merged:.2f}s"


@needs_ffmpeg
@pytest.mark.asyncio
async def test_speech_track_joins_lines_in_order_not_overlapping(tmp_path, monkeypatch):
    first = _make_tone(str(tmp_path / "l1.wav"), seconds=1.2, frequency=440)
    second = _make_tone(str(tmp_path / "l2.wav"), seconds=1.2, frequency=1320)

    async def fake_download(url, local_path):
        shutil.copy(url.replace("file://", ""), local_path)

    monkeypatch.setattr(mt, "download_file", fake_download)

    track, duration = await mt.build_scene_speech_track(
        [_line(1, 1, f"file://{first}"), _line(1, 2, f"file://{second}")], str(tmp_path)
    )
    assert 2.2 <= duration <= 2.8, f"lines were not laid end to end: {duration:.2f}s"

    samples = _decode_pcm(track)
    assert _dominant_hz(_window(samples, 0.2, 1.0)) == 440, "first line is not first"
    assert _dominant_hz(_window(samples, 1.4, 2.1)) == 1320, "second line does not follow"


@needs_ffmpeg
@pytest.mark.asyncio
async def test_multi_clip_scene_plays_its_speech_once(tmp_path, monkeypatch):
    clip_a = _make_clip(str(tmp_path / "a.mp4"), seconds=1.5, colour="red")
    clip_b = _make_clip(str(tmp_path / "b.mp4"), seconds=1.5, colour="blue")
    speech = _make_tone(str(tmp_path / "speech.wav"), seconds=1.0, frequency=880)

    monkeypatch.setattr(mt, "download_file", lambda url, path: shutil.copy(url, path))

    joined = mt.concat_scene_clips([clip_a, clip_b], str(tmp_path))
    assert 2.8 <= _duration(joined) <= 3.4, "clip join lost or gained time"
    # the source clip's own sound is gone from the joined scene
    result = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "a", "-show_entries",
                             "stream=index", "-of", "csv=p=0", joined], capture_output=True, text=True)
    assert result.stdout.strip() == "", "clip audio was kept"

    out = str(tmp_path / "scene.mp4")
    await mt.merge_scene_with_speech(joined, speech, out, "testrun")
    samples = _decode_pcm(out)
    # count how many separate 0.1s windows carry the tone: speech must not repeat
    hits = sum(
        1
        for start in [x * 0.1 for x in range(int((_duration(out) - 0.15) * 10))]
        if _dominant_hz(_window(samples, start, start + 0.1)) == 880
    )
    assert 6 <= hits <= 14, f"speech repeated across clips: {hits} windows carry the tone"


# ---------------------------------------------------------------------------
# 8 / 9. merge record and watermark for a single clip
# ---------------------------------------------------------------------------

class _FakeSession:
    def __init__(self):
        self.added = []

    def add(self, item):
        self.added.append(item)

    async def commit(self):
        pass

    async def refresh(self, item):
        pass


@pytest.mark.asyncio
async def test_merge_operation_created_and_completed_for_download_route():
    gen = type("G", (), {"id": uuid_lib.uuid4(), "user_id": uuid_lib.uuid4(), "quality_tier": "free"})()
    session = _FakeSession()
    scene_videos = [_clip(1, "s1.mp4"), _clip(2, "s2.mp4")]

    op = await mt.create_merge_operation(session, gen, scene_videos)
    assert op.merge_status == "IN_PROGRESS" and op.video_generation_id == gen.id
    assert [src["scene_id"] for src in op.input_sources] == ["scene_1", "scene_2"]

    await mt.finish_merge_operation(
        session, op, "COMPLETED", progress=100.0,
        output_file_url="https://cdn/final.mp4", clean_file_url="https://cdn/clean.mp4",
        processing_stats={"total_scenes": 2},
    )
    assert op.merge_status == "COMPLETED"
    assert op.output_file_url == "https://cdn/final.mp4"
    # the clean master is served only through the record (the route checks the plan)
    assert op.clean_file_url == "https://cdn/clean.mp4"


def test_merge_data_never_exposes_the_clean_master():
    source = open(os.path.join(os.path.dirname(mt.__file__), "merge_tasks.py")).read()
    assert '"clean_video_url": None' in source, "clean master must not be written into merge_data"


@needs_ffmpeg
@pytest.mark.asyncio
async def test_one_clip_result_is_finalized_and_watermarked(tmp_path, monkeypatch):
    clip = _make_clip(str(tmp_path / "clip.mp4"), seconds=2.0)
    uploaded = []
    watermarked = []

    async def fake_download(url, path):
        shutil.copy(clip, path)

    class _Files:
        async def upload_file(self, path, remote):
            uploaded.append(remote)
            return f"https://cdn/{os.path.basename(remote)}"

    def fake_watermark(source, target):
        watermarked.append(source)
        shutil.copy(source, target)
        return True

    monkeypatch.setattr(mt, "download_file", fake_download)
    monkeypatch.setattr(mt, "FileService", _Files)
    monkeypatch.setattr(mt, "apply_watermark_sync", fake_watermark)

    result = await mt.concatenate_final_video(
        [{"scene_id": "scene_1", "scene_number": 1, "video_url": "https://cdn/scene_1_merged_abc.mp4",
          "duration": 2.0, "has_audio": True, "speech_lines": 1, "shots": 1}],
        "gen-545",
        watermark=True,
    )
    assert watermarked, "one-clip video skipped the watermark step"
    assert result["final_video_url"].endswith("final_video.mp4")
    assert result["clean_video_url"] is not None
    assert any("final_video_clean.mp4" in name for name in uploaded)


# ---------------------------------------------------------------------------
# 5. retry: a raw scene clip in video_url must not be mistaken for a merge
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_retry_targets_merge_when_only_raw_clip_is_present(monkeypatch):
    """video_url is pre-set to the first raw clip by video generation (video_tasks),
    so the retry route must still pick AUDIO_VIDEO_MERGE for a never-merged run."""
    from app.api.routes.ai import routes as ai_routes

    raw_clip_run = {
        # video generation already wrote the FIRST raw clip into video_url
        "video_url": "https://cdn/scene_1_raw.mp4",
        "merge_data": {},
        "audio_files": {"characters": [{"audio_url": "https://cdn/l1.mp3"}], "narrator": []},
        "image_data": {"statistics": {"total_images_generated": 4}},
        "video_data": {"statistics": {"videos_generated": 2}},
        "lipsync_data": {"statistics": {"scenes_processed": 2}},
    }
    step = await ai_routes.determine_next_step_from_database("gen-545", raw_clip_run, None)
    assert step == ai_routes.PipelineStep.AUDIO_VIDEO_MERGE

    merged_run = dict(raw_clip_run)
    merged_run["merge_data"] = {
        "final_video_url": "https://cdn/final.mp4",
        "merge_operation_id": "abc",
    }
    step_after = await ai_routes.determine_next_step_from_database("gen-545", merged_run, None)
    assert step_after != ai_routes.PipelineStep.AUDIO_VIDEO_MERGE
