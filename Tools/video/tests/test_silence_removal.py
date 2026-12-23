"""Unit and real FFmpeg integration tests for silence and pause removal."""
import hashlib
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

import subtitles
from silence_removal import (
    InvalidSilenceRemoval,
    build_concat_filter,
    detect_silent_segments,
    drop_short,
    keep_intervals,
    merge_close,
    shrink,
    silent_runs,
    validate_silence_params,
)
from video_processor import probe, process_video


def make_paused_video(path: str, fps: int = 25) -> str:
    """Create a 6s H.264/AAC video: 2s tone (440 Hz) + 2s silence + 2s tone (440 Hz)."""
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc=size=320x240:rate={fps}:duration=6",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=2",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
        "-filter_complex", "[1:a][2:a][3:a]concat=n=3:v=0:a=1[aout]",
        "-map", "0:v", "-map", "[aout]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest", path,
    ]
    subprocess.run(cmd, check=True)
    return path


def make_all_silent_audio_video(path: str, seconds: int = 3) -> str:
    """Create a video with an audio track that is 100% digital silence."""
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:duration={seconds}",
        "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=mono:d={seconds}",
        "-map", "0:v", "-map", "1:a",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest", path,
    ]
    subprocess.run(cmd, check=True)
    return path


# --- Pure segment detection unit tests (no FFmpeg) ---

def test_validate_silence_params_profiles_and_defaults():
    cfg = validate_silence_params({})
    assert cfg == {
        "profile": "balanced",
        "thresholdDb": -35.0,
        "minPauseSec": 0.7,
        "marginMs": 150.0,
        "backgroundMusic": False,
    }
    soft = validate_silence_params({"profile": "soft", "backgroundMusic": True})
    assert soft["thresholdDb"] == -40.0 and soft["minPauseSec"] == 1.0 and soft["backgroundMusic"] is True


@pytest.mark.parametrize("bad_params", [
    {"imgId": "one-video"},
    {"profile": "turbo"},
    {"thresholdDb": -10},
    {"thresholdDb": -70},
    {"minPauseSec": 0.1},
    {"minPauseSec": 6.0},
    {"marginMs": -5},
    {"marginMs": 1500},
    {"backgroundMusic": "yes"},
    {"thresholdDb": float("nan")},
])
def test_validate_silence_params_rejects_invalid(bad_params):
    with pytest.raises(InvalidSilenceRemoval):
        validate_silence_params(bad_params)


def test_pure_segment_detection_and_guards():
    # 600 windows of 10 ms = 6.0 s: 2s loud (-10 dB), 2s silent (-70 dB), 2s loud (-10 dB)
    levels = [-10.0] * 200 + [-70.0] * 200 + [-10.0] * 200
    cfg = validate_silence_params({"profile": "balanced"})
    segs, ratio, reason = detect_silent_segments(levels, 0.01, 6.0, cfg)
    assert reason is None
    assert ratio == pytest.approx(1 / 3, abs=0.01)
    assert len(segs) == 1
    # 150 ms margin preserved on each side: [2.15, 3.85]
    assert segs[0][0] == pytest.approx(2.15, abs=0.02)
    assert segs[0][1] == pytest.approx(3.85, abs=0.02)

    keeps = keep_intervals(6.0, segs, 25.0)
    assert len(keeps) == 2
    fg = build_concat_filter(keeps, 25.0)
    assert "concat=n=2:v=1:a=1[outv][outa]" in fg and "afade=" in fg

    # Continuous audio -> none_found
    segs_none, _, reason_none = detect_silent_segments([-10.0] * 400, 0.01, 4.0, cfg)
    assert segs_none == [] and reason_none == "none_found"

    # >95% silent -> too_silent guard prevents deleting the whole video
    segs_all, _, reason_all = detect_silent_segments([-80.0] * 400, 0.01, 4.0, cfg)
    assert segs_all == [] and reason_all == "too_silent"

    assert merge_close([(1.0, 2.0), (2.05, 3.0)], 0.1) == [(1.0, 3.0)]
    assert shrink([(1.0, 2.0)], 0.15) == [(1.15, 1.85)]
    assert drop_short([(0.0, 0.3), (1.0, 2.0)], 0.7) == [(1.0, 2.0)]
    assert silent_runs([-50.0, -50.0, -10.0], -35.0, 0.1, 0.3) == [(0.0, 0.2)]


# --- Real FFmpeg integration tests ---

def test_silence_removal_cuts_pause_and_preserves_sync(tmp_path):
    src = make_paused_video(str(tmp_path / "paused.mp4"))
    before_sha = hashlib.sha256(Path(src).read_bytes()).hexdigest()
    out = str(tmp_path / "cut.mp4")
    seen_progress = []

    info = process_video(
        src,
        out,
        [{"procedure": "silence_removal", "params": {"profile": "balanced"}}],
        progress_cb=seen_progress.append,
    )
    assert info["has_audio"] and info["video_codec"] == "h264" and info["audio_codec"] == "aac"
    # 6.0 s minus ~1.7 s middle silence (2.0 s - 2*0.15 s margin) ~= 4.3 s
    assert 3.8 <= info["duration"] <= 4.7
    assert info["silence_removal"]["removed_segments"] == 1
    assert seen_progress[-1] == 100 and seen_progress == sorted(seen_progress)
    assert hashlib.sha256(Path(src).read_bytes()).hexdigest() == before_sha


def test_silence_removal_noops_safely_on_no_audio_continuous_and_all_silent(sample_video, silent_video, tmp_path):
    # 1) No audio stream -> safe no-op
    out_no_audio = str(tmp_path / "no_audio.mp4")
    res1 = process_video(silent_video, out_no_audio, [{"procedure": "silence_removal", "params": {"profile": "balanced"}}])
    assert res1["has_audio"] is False
    assert res1["duration"] == pytest.approx(2.0, abs=0.2)
    assert res1["silence_removal"]["reason"] == "no_audio"

    # 2) Continuous tone -> none_found safe no-op
    out_cont = str(tmp_path / "cont.mp4")
    res2 = process_video(sample_video, out_cont, [{"procedure": "silence_removal", "params": {"profile": "balanced"}}])
    assert res2["duration"] == pytest.approx(4.0, abs=0.2)
    assert res2["silence_removal"]["reason"] == "none_found"

    # 3) 100% silence -> too_silent safe no-op (does not produce empty/corrupt file)
    all_silent = make_all_silent_audio_video(str(tmp_path / "all_silent.mp4"), seconds=3)
    out_all_silent = str(tmp_path / "all_silent_out.mp4")
    res3 = process_video(all_silent, out_all_silent, [{"procedure": "silence_removal", "params": {"profile": "aggressive"}}])
    assert res3["duration"] == pytest.approx(3.0, abs=0.2)
    assert res3["silence_removal"]["reason"] == "too_silent"


def test_silence_removal_pipeline_ordering_with_subtitles_and_preview(tmp_path, monkeypatch):
    seen_durations = []

    class FakeRecognizer:
        def transcribe(self, path, **options):
            seen_durations.append(probe(path)["duration"])
            return iter([SimpleNamespace(start=0.2, end=1.2, text="After silence removal")]), None

    monkeypatch.setattr(subtitles, "speech_model", FakeRecognizer)

    src = make_paused_video(str(tmp_path / "paused.mp4"))
    out = str(tmp_path / "pipeline.mp4")
    tools = [
        {"procedure": "silence_removal", "params": {"profile": "balanced", "backgroundMusic": True}},
        {"procedure": "subtitles", "params": {}},
        {"procedure": "color_grade", "params": {"preset": "cinematic", "intensity": 70, "gamma": 1.0}},
    ]
    res = process_video(src, out, tools)
    # Subtitles saw the already-shortened video (~4.3 s, not 6.0 s)
    assert 3.8 <= seen_durations[0] <= 4.7
    assert res["duration"] == pytest.approx(seen_durations[0], abs=0.25)

    # Preview caps output duration to PREVIEW_SECONDS (~3 s)
    prev_out = str(tmp_path / "preview.mp4")
    prev_res = process_video(src, prev_out, [{"procedure": "silence_removal", "params": {"profile": "balanced"}}], preview=True)
    assert prev_res["duration"] <= 3.25


def test_duplicate_silence_removal_rejected(sample_video, tmp_path):
    out = str(tmp_path / "dup.mp4")
    with pytest.raises(InvalidSilenceRemoval, match="Only one"):
        process_video(
            sample_video,
            out,
            [
                {"procedure": "silence_removal", "params": {"profile": "balanced"}},
                {"procedure": "silence_removal", "params": {"profile": "soft"}},
            ],
        )
    assert not os.path.exists(out)
