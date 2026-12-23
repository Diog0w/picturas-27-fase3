"""Unit, worker, and video integration tests for polymorphic color grading (presets + 3D .cube LUTs)."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from PIL import Image, ImageChops, ImageStat

TOOLS_ROOT = Path(__file__).resolve().parents[2]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from utils.color_grade_core import (
    InvalidColorGrade,
    PRESETS,
    apply_color_grade,
    parse_cube_lut,
    validate_color_grade_params,
)
from utils.worker import ImageToolWorker, ToolInputError, load_image, save_image_atomic
from video_processor import probe, process_video


CG_CODES = {
    "wrong_procedure": 2600,
    "error_processing": 2601,
    "invalid_image": 2602,
    "invalid_params": 2603,
}


def cg_process_image(input_uri, output_uri, params):
    img = load_image(input_uri, CG_CODES["invalid_image"])
    try:
        graded = apply_color_grade(img, params)
    except InvalidColorGrade as exc:
        raise ToolInputError(str(exc), CG_CODES["invalid_params"]) from exc
    save_image_atomic(graded, output_uri)
    return {"preset": params.get("preset", "none")}


def make_cube(size=17, transform=None):
    lines = ['TITLE "Test LUT"', f"LUT_3D_SIZE {size}", "DOMAIN_MIN 0 0 0", "DOMAIN_MAX 1 1 1"]
    denom = size - 1
    for b in range(size):
        for g in range(size):
            for r in range(size):
                rgb = (r / denom, g / denom, b / denom)
                if transform:
                    rgb = transform(*rgb)
                lines.append(f"{rgb[0]:.6f} {rgb[1]:.6f} {rgb[2]:.6f}")
    return "\n".join(lines) + "\n"


def frame_at(path, t, tmp_path, name="frame.png"):
    out = str(tmp_path / name)
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-ss", str(t), "-i", path, "-frames:v", "1", out],
        check=True,
    )
    return Image.open(out).convert("RGB")


# --- 3D .cube LUT parsing & validation ---

def test_parse_cube_identity_and_channel_swap():
    size, table = parse_cube_lut(make_cube(17))
    assert size == 17
    assert len(table) == 17 ** 3 * 3

    # Swap R and B channels via a 3D .cube LUT to verify Pillow RGB ordering
    swap_lut = make_cube(17, transform=lambda r, g, b: (b, g, r))
    red_img = Image.new("RGB", (32, 32), (255, 0, 0))
    swapped = apply_color_grade(red_img, {"preset": "none", "intensity": 100, "lutContent": swap_lut})
    px = swapped.getpixel((16, 16))
    assert px[0] < 5 and px[1] < 5 and px[2] > 250


@pytest.mark.parametrize("bad_lut,pattern", [
    ("LUT_1D_SIZE 17\n0 0 0\n", "1D LUT"),
    ("LUT_3D_SIZE 9\n0 0 0\n", "Unsupported 3D LUT"),
    ("0.0 0.0 0.0\n", "Missing LUT_3D_SIZE"),
    ("LUT_3D_SIZE 17\nDOMAIN_MIN 0.1 0 0\n0 0 0\n", "DOMAIN_MIN"),
    ("LUT_3D_SIZE 17\nDOMAIN_MAX 1 1 2\n0 0 0\n", "DOMAIN_MAX"),
    ("LUT_3D_SIZE 17\n1.2 0.0 0.0\n", r"\[0\.0, 1\.0\]"),
    ("LUT_3D_SIZE 17\nnan 0.0 0.0\n", r"\[0\.0, 1\.0\]"),
    ("LUT_3D_SIZE 17\n0.5 0.5\n", "expected 3 RGB"),
    ("LUT_3D_SIZE 17\n0.0 0.0 0.0\n", "Expected 4913"),
])
def test_parse_cube_rejects_invalid_files(bad_lut, pattern):
    with pytest.raises(InvalidColorGrade, match=pattern):
        parse_cube_lut(bad_lut)


def test_parse_cube_rejects_oversized_payload():
    with pytest.raises(InvalidColorGrade, match="exceeds maximum"):
        parse_cube_lut(make_cube(17), max_bytes=1024)


@pytest.mark.parametrize("bad_params", [
    {"preset": "unknown"},
    {"preset": "sepia", "intensity": -5},
    {"preset": "sepia", "intensity": 105},
    {"preset": "sepia", "intensity": True},
    {"preset": "sepia", "gamma": 0.1},
    {"preset": "sepia", "gamma": 3.5},
    {"preset": "sepia", "gamma": float("nan")},
])
def test_validate_color_grade_rejects_bad_params(bad_params):
    with pytest.raises(InvalidColorGrade):
        validate_color_grade_params(bad_params)


# --- Image presets, blending, gamma, alpha preservation ---

@pytest.mark.parametrize("preset", [p for p in PRESETS if p != "none"])
def test_all_presets_modify_color_image(preset):
    img = Image.new("RGB", (64, 64), (180, 90, 60))
    out = apply_color_grade(img, {"preset": preset, "intensity": 100, "gamma": 1.0})
    assert out.size == img.size
    diff = sum(ImageChops.difference(img, out).getdata()[0])
    assert diff > 0


def test_intensity_zero_is_identity_and_rgba_preserves_alpha():
    img = Image.new("RGBA", (32, 32), (120, 180, 60, 128))
    noop = apply_color_grade(img, {"preset": "sepia", "intensity": 0})
    assert list(noop.getdata()) == list(img.getdata())

    graded = apply_color_grade(img, {"preset": "cinematic", "intensity": 100, "gamma": 1.5})
    assert graded.mode == "RGBA"
    assert graded.getpixel((10, 10))[3] == 128
    # Gamma > 1 brightens midtones
    mid = Image.new("RGB", (16, 16), (100, 100, 100))
    brighter = apply_color_grade(mid, {"preset": "none", "intensity": 100, "gamma": 2.0})
    assert brighter.getpixel((0, 0))[0] > 140


# --- Resilient RabbitMQ image worker protocol tests ---

class _FakeChannel:
    def __init__(self):
        self.published = []
        self.acked = []

    def basic_publish(self, exchange, routing_key, body, properties=None):
        self.published.append((exchange, routing_key, json.loads(body)))

    def basic_ack(self, delivery_tag):
        self.acked.append(delivery_tag)


class _FakeMethod:
    def __init__(self, tag):
        self.delivery_tag = tag


def test_color_grade_image_worker_success_and_error_correlation(tmp_path):
    ch = _FakeChannel()
    worker = ImageToolWorker("picturas-color-grade-tool-ms", "color_grade", "color_grade_queue", cg_process_image, CG_CODES)
    worker._channel = ch

    src = tmp_path / "in.png"
    dst = tmp_path / "out.png"
    Image.new("RGB", (64, 64), (200, 100, 50)).save(src)

    msg = {
        "messageId": "req-cg-1",
        "procedure": "color_grade",
        "parameters": {
            "inputImageURI": str(src),
            "outputImageURI": str(dst),
            "preset": "sepia",
            "intensity": 100,
            "gamma": 1.0,
        },
    }
    worker.handle_message(ch, _FakeMethod(1), None, json.dumps(msg).encode())
    assert ch.acked == [1]
    assert dst.is_file()
    _, rk, reply = ch.published[-1]
    assert rk == "project_queue"
    assert reply["status"] == "success"
    assert reply["correlationId"] == "req-cg-1"

    # Invalid LUT must reply with status=error, matching correlationId, and error.msg
    bad_dst = tmp_path / "bad_out.png"
    bad_msg = {
        "messageId": "req-cg-2",
        "procedure": "color_grade",
        "parameters": {
            "inputImageURI": str(src),
            "outputImageURI": str(bad_dst),
            "preset": "none",
            "lutContent": "LUT_1D_SIZE 17\n0 0 0\n",
        },
    }
    worker.handle_message(ch, _FakeMethod(2), None, json.dumps(bad_msg).encode())
    assert ch.acked == [1, 2]
    assert not bad_dst.exists()
    _, _, err_reply = ch.published[-1]
    assert err_reply["status"] == "error"
    assert err_reply["correlationId"] == "req-cg-2"
    assert err_reply["error"]["code"] == CG_CODES["invalid_params"]
    assert "1D LUT" in err_reply["error"]["msg"]


# --- Video integration tests (real FFmpeg) ---

def test_video_color_grade_preset_and_lut(sample_video, tmp_path):
    before_sha = hashlib.sha256(Path(sample_video).read_bytes()).hexdigest()
    out_bw = str(tmp_path / "bw.mp4")
    info = process_video(
        sample_video,
        out_bw,
        [{"procedure": "color_grade", "params": {"preset": "bw", "intensity": 100, "gamma": 1.0}}],
    )
    assert info["has_audio"] and info["video_codec"] == "h264"
    assert hashlib.sha256(Path(sample_video).read_bytes()).hexdigest() == before_sha

    # B&W video frame must have nearly identical R, G, B channel means
    frame = frame_at(out_bw, 1.0, tmp_path, "bw.png")
    r_mean, g_mean, b_mean = ImageStat.Stat(frame).mean
    assert abs(r_mean - g_mean) < 3.0 and abs(g_mean - b_mean) < 3.0

    # Custom 3D .cube LUT (channel swap) on video
    out_lut = str(tmp_path / "lut.mp4")
    swap_lut = make_cube(17, transform=lambda r, g, b: (b, g, r))
    info_lut = process_video(
        sample_video,
        out_lut,
        [{"procedure": "color_grade", "params": {"preset": "none", "intensity": 100, "lutContent": swap_lut}}],
        preview=True,
    )
    assert info_lut["duration"] == pytest.approx(3.0, abs=0.2)


def test_video_color_grade_invalid_params_leave_no_partial_output(sample_video, tmp_path):
    out = str(tmp_path / "bad.mp4")
    with pytest.raises(InvalidColorGrade):
        process_video(
            sample_video,
            out,
            [{"procedure": "color_grade", "params": {"preset": "invalid_preset"}}],
        )
    assert not os.path.exists(out)
