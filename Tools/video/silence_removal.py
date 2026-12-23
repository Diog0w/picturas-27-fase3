"""Automatic silence and pause removal stage for video pipelines.

Adapted from Phase 1 submission of group PL2-G6 (UC-VID-001):
- Audio-only streaming RMS analysis in 10 ms windows (optional voice-band filter
  for videos with background music).
- Pure segment detection logic with safety margins so speech syllables are never
  clipped and over-silent (>95%) or silent-free videos safely become no-ops.
- Frame-aligned FFmpeg trim/atrim/afade/concat filtergraph preserving A/V sync
  and leaving no partial output on failure.
"""
from array import array
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ANALYSIS_SAMPLE_RATE = 16000
ANALYSIS_WINDOW_SEC = 0.01  # 10 ms window resolution
VOICE_BAND_HZ = (200, 3400)

THRESHOLD_DB_RANGE = (-60.0, -20.0)
MIN_PAUSE_SEC_RANGE = (0.3, 5.0)
MARGIN_MS_RANGE = (0.0, 1000.0)

PROFILES = {
    "soft": {"thresholdDb": -40.0, "minPauseSec": 1.0, "marginMs": 250.0},
    "balanced": {"thresholdDb": -35.0, "minPauseSec": 0.7, "marginMs": 150.0},
    "aggressive": {"thresholdDb": -30.0, "minPauseSec": 0.4, "marginMs": 80.0},
}
DEFAULT_PROFILE = "balanced"

MERGE_GAP_SEC = 0.1
MAX_SILENCE_RATIO = 0.95
FADE_SEC = 0.01
MAX_AV_DESYNC_SEC = float(os.getenv("SILENCE_MAX_AV_DESYNC_SEC", "0.08"))
MAX_DURATION_ERROR_SEC = 0.5
X264_PRESET = os.getenv("SILENCE_X264_PRESET", "veryfast")
X264_CRF = os.getenv("SILENCE_X264_CRF", "23")


class InvalidSilenceRemoval(ValueError):
    """Invalid silence removal parameters or pipeline placement."""


def _finite_number(value, name: str, lo: float, hi: float) -> float:
    if isinstance(value, bool):
        raise InvalidSilenceRemoval(f"Parameter '{name}' must be a number")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise InvalidSilenceRemoval(f"Parameter '{name}' must be a number") from exc
    if not math.isfinite(num):
        raise InvalidSilenceRemoval(f"Parameter '{name}' must be finite")
    if num < lo or num > hi:
        raise InvalidSilenceRemoval(
            f"Parameter '{name}' must be between {lo:g} and {hi:g}"
        )
    return num


def validate_silence_params(params: dict | None) -> dict:
    """Validate and normalize silence removal parameters."""
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise InvalidSilenceRemoval("Silence removal parameters must be an object")
    if params.get("imgId") is not None:
        raise InvalidSilenceRemoval("Silence removal applies to all videos, not a single video")

    raw_profile = params.get("profile", DEFAULT_PROFILE)
    if raw_profile is None or raw_profile == "":
        raw_profile = DEFAULT_PROFILE
    if not isinstance(raw_profile, str):
        raise InvalidSilenceRemoval("Profile must be a string")
    profile = raw_profile.lower()
    if profile not in (*PROFILES.keys(), "custom"):
        raise InvalidSilenceRemoval(
            "Profile must be 'soft', 'balanced', 'aggressive', or 'custom'"
        )

    base = PROFILES.get(profile, PROFILES[DEFAULT_PROFILE])
    threshold_db = _finite_number(
        params.get("thresholdDb", base["thresholdDb"]),
        "thresholdDb",
        *THRESHOLD_DB_RANGE,
    )
    min_pause_sec = _finite_number(
        params.get("minPauseSec", base["minPauseSec"]),
        "minPauseSec",
        *MIN_PAUSE_SEC_RANGE,
    )
    margin_ms = _finite_number(
        params.get("marginMs", base["marginMs"]),
        "marginMs",
        *MARGIN_MS_RANGE,
    )

    bg = params.get("backgroundMusic", False)
    if not isinstance(bg, bool):
        raise InvalidSilenceRemoval("Parameter 'backgroundMusic' must be a boolean")

    return {
        "profile": profile,
        "thresholdDb": threshold_db,
        "minPauseSec": min_pause_sec,
        "marginMs": margin_ms,
        "backgroundMusic": bg,
    }


def silent_runs(
    levels_db: list[float],
    threshold_db: float,
    window_sec: float,
    duration_sec: float,
) -> list[tuple[float, float]]:
    """Find contiguous time intervals whose RMS level stays below threshold_db."""
    runs: list[tuple[float, float]] = []
    start = None
    for idx, level in enumerate(levels_db):
        if level < threshold_db:
            if start is None:
                start = idx
        elif start is not None:
            runs.append((start * window_sec, min(idx * window_sec, duration_sec)))
            start = None
    if start is not None:
        runs.append((start * window_sec, duration_sec))
    return [(s, e) for (s, e) in runs if e > s]


def merge_close(segments: list[tuple[float, float]], max_gap_sec: float) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for s, e in sorted(segments):
        if merged and s - merged[-1][1] < max_gap_sec:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def shrink(segments: list[tuple[float, float]], margin_sec: float) -> list[tuple[float, float]]:
    """Keep speech margin before and after every cut so syllables are not clipped."""
    out: list[tuple[float, float]] = []
    for s, e in segments:
        s2, e2 = s + margin_sec, e - margin_sec
        if e2 > s2:
            out.append((s2, e2))
    return out


def drop_short(segments: list[tuple[float, float]], min_sec: float) -> list[tuple[float, float]]:
    return [(s, e) for (s, e) in segments if (e - s) >= min_sec - 1e-9]


def detect_silent_segments(
    levels_db: list[float],
    window_sec: float,
    duration_sec: float,
    cfg: dict,
) -> tuple[list[tuple[float, float]], float, str | None]:
    """Return (silent_segments, silence_ratio, noop_reason)."""
    if not levels_db or duration_sec <= 0:
        return [], 0.0, "none_found"

    runs = silent_runs(levels_db, cfg["thresholdDb"], window_sec, duration_sec)
    silent_time = sum(e - s for s, e in runs)
    silence_ratio = silent_time / duration_sec

    if silence_ratio > MAX_SILENCE_RATIO:
        return [], silence_ratio, "too_silent"

    segs = merge_close(runs, MERGE_GAP_SEC)
    segs = shrink(segs, cfg["marginMs"] / 1000.0)
    segs = drop_short(segs, cfg["minPauseSec"])
    segs = merge_close(segs, MERGE_GAP_SEC)

    if not segs:
        return [], silence_ratio, "none_found"
    return segs, silence_ratio, None


def _snap_to_frame(t: float, fps: float) -> float:
    if fps and fps > 0:
        return round(t * fps) / fps
    return t


def keep_intervals(
    duration_sec: float,
    remove_segments: list[tuple[float, float]],
    fps: float,
) -> list[tuple[float, float]]:
    """Compute the frame-aligned complement intervals to retain."""
    if not remove_segments:
        return [(0.0, duration_sec)]

    merged = merge_close(
        [(max(0.0, s), min(duration_sec, e)) for s, e in remove_segments if e > s],
        1e-3,
    )
    min_keep = (2.0 / fps) if (fps and fps > 0) else 0.05
    keeps: list[tuple[float, float]] = []
    cursor = 0.0

    for s, e in merged:
        s_snap = max(cursor, _snap_to_frame(s, fps))
        e_snap = min(duration_sec, _snap_to_frame(e, fps))
        if s_snap - cursor >= min_keep:
            keeps.append((cursor, s_snap))
        cursor = max(cursor, e_snap)

    if duration_sec - cursor >= min_keep:
        keeps.append((cursor, duration_sec))
    return keeps


def build_concat_filter(keeps: list[tuple[float, float]], fps: float) -> str:
    """Build an FFmpeg filtergraph that cuts video/audio together with smooth fades."""
    parts: list[str] = []
    last = len(keeps) - 1
    half = (0.5 / fps) if (fps and fps > 0) else 0.0

    for idx, (start, end) in enumerate(keeps):
        v_start = max(0.0, start - half)
        v_end = max(v_start + 1e-4, end - half)
        length = end - start
        fade = min(FADE_SEC, length / 4.0)

        a_filters = ["asetpts=PTS-STARTPTS"]
        if idx > 0 and fade > 1e-4:
            a_filters.append(f"afade=t=in:st=0:d={fade:.4f}")
        if idx < last and fade > 1e-4:
            a_filters.append(f"afade=t=out:st={max(0.0, length - fade):.6f}:d={fade:.4f}")

        parts.append(f"[0:v:0]trim=start={v_start:.6f}:end={v_end:.6f},setpts=PTS-STARTPTS[v{idx}]")
        parts.append(f"[0:a:0]atrim=start={start:.6f}:end={end:.6f},{','.join(a_filters)}[a{idx}]")

    streams = "".join(f"[v{idx}][a{idx}]" for idx in range(len(keeps)))
    parts.append(f"{streams}concat=n={len(keeps)}:v=1:a=1[outv][outa]")
    return ";\n".join(parts)


def read_audio_levels(
    input_path: str,
    duration_sec: float,
    background_music: bool,
    progress_cb=None,
) -> list[float]:
    """Stream mono 16 kHz PCM from FFmpeg and compute 10 ms RMS levels in dBFS."""
    sr = ANALYSIS_SAMPLE_RATE
    win = int(round(sr * ANALYSIS_WINDOW_SEC))
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", input_path, "-vn"]
    if background_music:
        lo, hi = VOICE_BAND_HZ
        cmd += ["-af", f"highpass=f={lo},lowpass=f={hi}"]
    cmd += ["-ac", "1", "-ar", str(sr), "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"]

    try:
        import numpy as np
    except ImportError:
        np = None

    expected_bytes = max(1, int(duration_sec * sr * 2))
    chunk_bytes = win * 2 * 500
    levels: list[float] = []
    read_bytes = 0
    last_pct = -1

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    leftover = b""
    try:
        while True:
            chunk = proc.stdout.read(chunk_bytes)
            if not chunk:
                break
            read_bytes += len(chunk)
            buf = leftover + chunk
            usable = len(buf) - (len(buf) % (win * 2))
            if usable > 0:
                if np is not None:
                    block = (
                        np.frombuffer(buf[:usable], dtype="<i2")
                        .astype(np.float32)
                        .reshape(-1, win)
                        / 32768.0
                    )
                    rms = np.sqrt(np.mean(block * block, axis=1))
                    levels.extend((20.0 * np.log10(rms + 1e-10)).tolist())
                else:
                    samples = array("h")
                    samples.frombytes(buf[:usable])
                    for offset in range(0, len(samples), win):
                        acc = 0.0
                        for s in samples[offset : offset + win]:
                            v = s / 32768.0
                            acc += v * v
                        rms_val = math.sqrt(acc / win)
                        levels.append(20.0 * math.log10(rms_val + 1e-10))
            leftover = buf[usable:]

            if progress_cb:
                pct = min(99, int(read_bytes * 100 / expected_bytes))
                if pct - last_pct >= 5:
                    last_pct = pct
                    progress_cb(pct)

        stderr = proc.stderr.read().decode("utf-8", errors="replace")
        code = proc.wait(timeout=300)
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        raise

    if code != 0:
        raise RuntimeError(f"Could not analyze video audio: {stderr[-500:]}")

    rem_usable = len(leftover) - (len(leftover) % 2)
    if rem_usable > 0:
        samples = array("h")
        samples.frombytes(leftover[:rem_usable])
        acc = sum((s / 32768.0) ** 2 for s in samples)
        levels.append(20.0 * math.log10(math.sqrt(acc / len(samples)) + 1e-10))
    return levels


def remove_silences(
    input_path: str,
    output_path: str,
    info: dict,
    params: dict | None,
    progress=None,
) -> dict:
    """Detect and cut silent pauses from input_path, writing MP4 atomically to output_path."""
    cfg = validate_silence_params(params)
    cb = progress or (lambda _: None)

    if not info.get("has_audio"):
        shutil.copyfile(input_path, output_path)
        cb(100)
        return {"removed_segments": 0, "removed_seconds": 0.0, "reason": "no_audio"}

    duration = float(info["duration"])
    fps = float(info.get("fps") or 25.0)

    levels = read_audio_levels(
        input_path,
        duration,
        cfg["backgroundMusic"],
        progress_cb=lambda p: cb(int(p * 0.35)),
    )
    cb(35)

    removed, silence_ratio, reason = detect_silent_segments(
        levels, ANALYSIS_WINDOW_SEC, duration, cfg
    )
    if not removed:
        shutil.copyfile(input_path, output_path)
        cb(100)
        return {
            "removed_segments": 0,
            "removed_seconds": 0.0,
            "silence_ratio": round(silence_ratio, 3),
            "reason": reason,
        }

    keeps = keep_intervals(duration, removed, fps)
    if not keeps:
        shutil.copyfile(input_path, output_path)
        cb(100)
        return {
            "removed_segments": 0,
            "removed_seconds": 0.0,
            "silence_ratio": round(silence_ratio, 3),
            "reason": "too_silent",
        }

    expected = sum(b - a for a, b in keeps)
    target = Path(output_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="silence-", dir=target.parent) as work:
        work_dir = Path(work)
        script = work_dir / "filtergraph.txt"
        tmp_out = work_dir / "cut.mp4"
        script.write_text(build_concat_filter(keeps, fps), encoding="utf-8")

        cmd = [
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-i", str(Path(input_path).resolve()),
            "-filter_complex_script", str(script),
            "-map", "[outv]", "-map", "[outa]",
            "-c:v", "libx264", "-preset", X264_PRESET, "-crf", X264_CRF,
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats",
            str(tmp_out),
        ]

        timeout_s = max(180, int(duration * 4 + 60))
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        last_pct = 35
        try:
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="ignore").strip()
                if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                    try:
                        done_sec = int(line.split("=", 1)[1]) / 1_000_000.0
                    except ValueError:
                        continue
                    pct = min(98, 35 + int(done_sec * 63 / max(expected, 0.001)))
                    if pct - last_pct >= 2:
                        last_pct = pct
                        cb(pct)
            stderr = proc.stderr.read().decode("utf-8", errors="replace")
            code = proc.wait(timeout=timeout_s)
        except BaseException:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            raise

        if code != 0 or not tmp_out.is_file() or tmp_out.stat().st_size == 0:
            raise RuntimeError(f"Could not cut silent segments: {stderr[-500:]}")

        os.replace(tmp_out, target)

    cb(100)
    return {
        "removed_segments": len(removed),
        "removed_seconds": round(max(0.0, duration - expected), 3),
        "expected_duration": round(expected, 3),
        "silence_ratio": round(silence_ratio, 3),
    }
