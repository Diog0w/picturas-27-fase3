"""Unit, worker, and video integration tests for polymorphic face anonymization (OpenCV YuNet)."""
import hashlib
import json
import os
from pathlib import Path
import sys

import pytest
from PIL import Image, ImageChops

TOOLS_ROOT = Path(__file__).resolve().parents[2]
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from utils.blur_faces_core import (
    FaceAnonymizer,
    FaceDetector,
    InvalidBlurFaces,
    apply_blur_faces,
    blur_kernel,
    expand_box,
    pixel_cells,
    resolve_model_path,
    validate_blur_faces_params,
)
from utils.worker import ImageToolWorker, ToolInputError, load_image, save_image_atomic
import effects
from video_processor import process_video


BF_CODES = {
    "wrong_procedure": 2500,
    "error_processing": 2501,
    "invalid_image": 2502,
    "invalid_params": 2503,
}


def bf_process_image(input_uri, output_uri, params):
    img = load_image(input_uri, BF_CODES["invalid_image"])
    try:
        out_img, faces = apply_blur_faces(img, params)
    except InvalidBlurFaces as exc:
        raise ToolInputError(str(exc), BF_CODES["invalid_params"]) from exc
    save_image_atomic(out_img, output_uri)
    return {"facesDetected": faces}


class _StubDetector:
    def __init__(self, boxes):
        self.boxes = boxes
        self.calls = 0

    def detect_bgr(self, frame_bgr):
        self.calls += 1
        return list(self.boxes)


def _checker_image(size=(160, 160), mode="RGB"):
    img = Image.new(mode, size)
    px = img.load()
    for y in range(size[1]):
        for x in range(size[0]):
            v = 240 if ((x // 4) + (y // 4)) % 2 == 0 else 20
            px[x, y] = (v, 100, 255 - v, 200) if mode == "RGBA" else (v, 100, 255 - v)
    return img


# --- Rules & parameter validation ---

def test_blur_faces_rules_and_bounds():
    cfg = validate_blur_faces_params(None)
    assert cfg == {"mode": "blur", "strength": 5.0, "padding": 20.0}

    assert expand_box(10, 10, 40, 40, 25, 100, 100) == (0, 0, 60, 60)
    assert expand_box(95, 95, 20, 20, 0, 100, 100) == (95, 95, 100, 100)
    assert expand_box(110, 110, 10, 10, 0, 100, 100) is None

    for s in range(1, 11):
        k = blur_kernel(s, 60, 60)
        assert k >= 3 and k % 2 == 1
    assert pixel_cells(1) > pixel_cells(10) >= 4


@pytest.mark.parametrize("bad_params", [
    {"mode": "mosaic"},
    {"mode": "blur", "strength": 0},
    {"mode": "blur", "strength": 11},
    {"mode": "blur", "strength": True},
    {"mode": "blur", "padding": -1},
    {"mode": "blur", "padding": 101},
    {"mode": "blur", "padding": float("inf")},
])
def test_validate_blur_faces_rejects_invalid_params(bad_params):
    with pytest.raises(InvalidBlurFaces):
        validate_blur_faces_params(bad_params)


# --- Real YuNet ONNX model load & inference check ---

def test_yunet_model_loads_and_runs_locally():
    import numpy as np

    model_path = resolve_model_path()
    assert os.path.isfile(model_path)
    detector = FaceDetector(model_path=model_path)
    blank = np.zeros((240, 320, 3), dtype=np.uint8)
    assert detector.detect_bgr(blank) == []
    # Resizing dynamically updates input size without error
    bigger = np.zeros((480, 640, 3), dtype=np.uint8)
    assert detector.detect_bgr(bigger) == []


# --- Region anonymization, alpha preservation, stride reuse ---

@pytest.mark.parametrize("mode", ["blur", "pixelate"])
def test_anonymize_modifies_only_roi_and_preserves_alpha(mode):
    img = _checker_image((160, 160), mode="RGBA")
    stub = _StubDetector([(50, 50, 60, 60)])
    out, faces = apply_blur_faces(img, {"mode": mode, "strength": 8, "padding": 0}, detector=stub)
    assert faces == 1
    assert out.mode == "RGBA"
    # Exterior top-left corner untouched
    assert out.getpixel((4, 4)) == img.getpixel((4, 4))
    # Alpha inside face ROI preserved
    assert out.getpixel((70, 70))[3] == 200
    # Pixels inside ROI changed
    roi_diff = sum(
        ImageChops.difference(
            img.crop((52, 52, 108, 108)).convert("RGB"),
            out.crop((52, 52, 108, 108)).convert("RGB"),
        ).convert("L").getdata()
    )
    assert roi_diff > 1000


def test_zero_faces_is_safe_noop():
    img = _checker_image((64, 64), mode="RGB")
    out, faces = apply_blur_faces(img, {"mode": "blur", "strength": 5, "padding": 20}, detector=_StubDetector([]))
    assert faces == 0
    assert list(out.getdata()) == list(img.getdata())


def test_video_stride_reuses_boxes_and_redetects_on_size_change():
    stub = _StubDetector([(20, 20, 30, 30)])
    anon = FaceAnonymizer({"mode": "blur", "strength": 5, "padding": 10}, detect_every=3, detector=stub)
    frame_a = _checker_image((120, 120))
    for _ in range(6):
        anon(frame_a)
    # Frames 0 and 3 trigger detection (2 calls across 6 frames)
    assert stub.calls == 2
    # Resolution change forces immediate re-detection
    anon(_checker_image((160, 120)))
    assert stub.calls == 3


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


def test_blur_faces_image_worker_success_and_validation_error(tmp_path):
    ch = _FakeChannel()
    worker = ImageToolWorker("picturas-blur-faces-tool-ms", "blur_faces", "blur_faces_queue", bf_process_image, BF_CODES)
    worker._channel = ch

    src = tmp_path / "photo.png"
    dst = tmp_path / "anon.png"
    _checker_image((128, 128)).save(src)

    msg = {
        "messageId": "req-bf-1",
        "procedure": "blur_faces",
        "parameters": {
            "inputImageURI": str(src),
            "outputImageURI": str(dst),
            "mode": "pixelate",
            "strength": 6,
            "padding": 15,
        },
    }
    worker.handle_message(ch, _FakeMethod(1), None, json.dumps(msg).encode())
    assert ch.acked == [1]
    assert dst.is_file()
    _, rk, reply = ch.published[-1]
    assert rk == "project_queue"
    assert reply["status"] == "success"
    assert reply["correlationId"] == "req-bf-1"
    assert reply["metadata"]["facesDetected"] == 0

    bad_dst = tmp_path / "bad.png"
    bad_msg = {
        "messageId": "req-bf-2",
        "procedure": "blur_faces",
        "parameters": {
            "inputImageURI": str(src),
            "outputImageURI": str(bad_dst),
            "mode": "blur",
            "strength": 99,
        },
    }
    worker.handle_message(ch, _FakeMethod(2), None, json.dumps(bad_msg).encode())
    assert ch.acked == [1, 2]
    assert not bad_dst.exists()
    _, _, err_reply = ch.published[-1]
    assert err_reply["status"] == "error"
    assert err_reply["correlationId"] == "req-bf-2"
    assert err_reply["error"]["code"] == BF_CODES["invalid_params"]
    assert "strength" in err_reply["error"]["msg"]


# --- Video integration tests (real FFmpeg) ---

def test_video_blur_faces_chains_with_color_grade_in_single_pass(sample_video, tmp_path):
    before_sha = hashlib.sha256(Path(sample_video).read_bytes()).hexdigest()
    out = str(tmp_path / "anon_graded.mp4")
    info = process_video(
        sample_video,
        out,
        [
            {"procedure": "blur_faces", "params": {"mode": "blur", "strength": 5, "padding": 20}},
            {"procedure": "color_grade", "params": {"preset": "warm", "intensity": 80, "gamma": 1.0}},
        ],
        preview=True,
    )
    assert info["has_audio"] and info["video_codec"] == "h264"
    assert info["duration"] == pytest.approx(3.0, abs=0.2)
    assert hashlib.sha256(Path(sample_video).read_bytes()).hexdigest() == before_sha


def test_video_blur_faces_invalid_params_rejected(sample_video, tmp_path):
    out = str(tmp_path / "bad.mp4")
    with pytest.raises(InvalidBlurFaces):
        process_video(
            sample_video,
            out,
            [{"procedure": "blur_faces", "params": {"mode": "invalid"}}],
        )
    assert not os.path.exists(out)
