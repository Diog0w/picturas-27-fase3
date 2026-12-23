"""Shared face anonymization engine (OpenCV YuNet + Gaussian blur / pixelate).

Used by both the image microservice (Tools/blur_faces) and the video worker
(Tools/video) to provide polymorphic face anonymization across images and videos.

Adapted from Phase 1 submission of group PL2-G5 (UC-VID-004): YuNet ONNX model,
bounding-box expansion, downscaled Gaussian blur, pixelation cells, and N-frame
detection stride for video performance.
"""
import math
import os
from pathlib import Path

from PIL import Image

MODES = ("blur", "pixelate")
MIN_STRENGTH, MAX_STRENGTH = 1.0, 10.0
MIN_PADDING, MAX_PADDING = 0.0, 100.0
DEFAULTS = {"mode": "blur", "strength": 5.0, "padding": 20.0}

DETECT_EVERY = max(1, int(os.getenv("BLUR_FACES_DETECT_EVERY", "3")))
SCORE_THRESHOLD = float(os.getenv("BLUR_FACES_SCORE_THRESHOLD", "0.6"))
DETECT_MAX_SIDE = max(128, int(os.getenv("BLUR_FACES_DETECT_MAX_SIDE", "640")))
BLUR_DOWNSCALE = 4


class InvalidBlurFaces(ValueError):
    """Invalid face anonymization parameters."""


def resolve_model_path() -> str:
    env_path = os.getenv("BLUR_FACES_MODEL_PATH")
    if env_path:
        if os.path.isfile(env_path):
            return env_path
        raise FileNotFoundError(f"Face detection model not found at {env_path}")

    here = Path(__file__).resolve().parent
    candidates = [
        here.parent / "models" / "face_detection_yunet_2023mar.onnx",
        here / "models" / "face_detection_yunet_2023mar.onnx",
        Path("/app/models/face_detection_yunet_2023mar.onnx"),
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    raise FileNotFoundError(
        "Face detection model 'face_detection_yunet_2023mar.onnx' not found"
    )


def _finite_number(value, name: str, lo: float, hi: float) -> float:
    if isinstance(value, bool):
        raise InvalidBlurFaces(f"Parameter '{name}' must be a number")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise InvalidBlurFaces(f"Parameter '{name}' must be a number") from exc
    if not math.isfinite(num):
        raise InvalidBlurFaces(f"Parameter '{name}' must be finite")
    if num < lo or num > hi:
        raise InvalidBlurFaces(f"Parameter '{name}' must be between {lo:g} and {hi:g}")
    return num


def validate_blur_faces_params(params: dict | None) -> dict:
    """Validate and normalize face anonymization parameters."""
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise InvalidBlurFaces("Face anonymization parameters must be an object")

    mode = params.get("mode", DEFAULTS["mode"])
    if mode is None or mode == "":
        mode = DEFAULTS["mode"]
    if not isinstance(mode, str) or mode not in MODES:
        raise InvalidBlurFaces("Anonymization mode must be 'blur' or 'pixelate'")

    strength = _finite_number(
        params.get("strength", DEFAULTS["strength"]),
        "strength",
        MIN_STRENGTH,
        MAX_STRENGTH,
    )
    padding = _finite_number(
        params.get("padding", DEFAULTS["padding"]),
        "padding",
        MIN_PADDING,
        MAX_PADDING,
    )

    return {
        "mode": mode,
        "strength": strength,
        "padding": padding,
    }


def expand_box(x: float, y: float, w: float, h: float, padding: float, frame_w: int, frame_h: int):
    """Expand a face bounding box by `padding`% and clamp to image bounds."""
    pad = int(round(max(w, h) * padding / 100.0))
    x0 = max(0, int(x) - pad)
    y0 = max(0, int(y) - pad)
    x1 = min(frame_w, int(x + w) + pad)
    y1 = min(frame_h, int(y + h) + pad)
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def blur_kernel(strength: float, box_w: int, box_h: int) -> int:
    """Odd Gaussian kernel size proportional to region size and strength."""
    k = int(max(box_w, box_h) * strength / 15.0)
    k = max(3, k)
    return k if k % 2 == 1 else k + 1


def pixel_cells(strength: float) -> int:
    """Blocks per side for pixelation: higher strength -> larger blocks."""
    return max(4, 22 - 2 * int(round(strength)))


class FaceDetector:
    """OpenCV YuNet detector operating on a downscaled copy for fast CPU inference."""

    def __init__(self, model_path: str | None = None, score_threshold: float = SCORE_THRESHOLD):
        import cv2

        self._cv2 = cv2
        self._model_path = model_path or resolve_model_path()
        self._score_threshold = score_threshold
        self._input_size: tuple[int, int] | None = None
        self._detector = None

    def _ensure_detector(self, frame_w: int, frame_h: int) -> tuple[float, tuple[int, int]]:
        scale = min(1.0, DETECT_MAX_SIDE / float(max(frame_w, frame_h)))
        size = (max(1, int(round(frame_w * scale))), max(1, int(round(frame_h * scale))))
        if self._detector is None:
            self._detector = self._cv2.FaceDetectorYN.create(
                self._model_path, "", size, self._score_threshold
            )
            self._input_size = size
        elif self._input_size != size:
            self._detector.setInputSize(size)
            self._input_size = size
        return scale, size

    def detect_bgr(self, frame_bgr) -> list[tuple[float, float, float, float]]:
        h, w = frame_bgr.shape[:2]
        if w <= 0 or h <= 0:
            return []
        scale, size = self._ensure_detector(w, h)
        if scale < 1.0:
            small = self._cv2.resize(frame_bgr, size, interpolation=self._cv2.INTER_AREA)
        else:
            small = frame_bgr
        _, faces = self._detector.detect(small)
        if faces is None:
            return []
        return [tuple(float(v) / scale for v in face[:4]) for face in faces]


def anonymize_bgr(frame_bgr, boxes: list[tuple[float, float, float, float]], cfg: dict):
    """Apply blur or pixelation in-place to detected boxes on a BGR numpy frame."""
    if not boxes:
        return frame_bgr
    import cv2

    h, w = frame_bgr.shape[:2]
    mode = cfg["mode"]
    strength = float(cfg["strength"])
    padding = float(cfg["padding"])

    for x, y, bw, bh in boxes:
        box = expand_box(x, y, bw, bh, padding, w, h)
        if box is None:
            continue
        x0, y0, x1, y1 = box
        roi = frame_bgr[y0:y1, x0:x1]
        if roi.size == 0:
            continue
        if mode == "pixelate":
            cells = pixel_cells(strength)
            small = cv2.resize(roi, (cells, cells), interpolation=cv2.INTER_LINEAR)
            frame_bgr[y0:y1, x0:x1] = cv2.resize(
                small, (x1 - x0, y1 - y0), interpolation=cv2.INTER_NEAREST
            )
        else:
            sw = max(1, (x1 - x0) // BLUR_DOWNSCALE)
            sh = max(1, (y1 - y0) // BLUR_DOWNSCALE)
            small = cv2.resize(roi, (sw, sh), interpolation=cv2.INTER_AREA)
            k = blur_kernel(strength, sw, sh)
            blurred = cv2.GaussianBlur(small, (k, k), 0)
            frame_bgr[y0:y1, x0:x1] = cv2.resize(
                blurred, (x1 - x0, y1 - y0), interpolation=cv2.INTER_LINEAR
            )
    return frame_bgr


class FaceAnonymizer:
    """Stateful face anonymizer supporting both single images and video frame streams."""

    def __init__(self, params: dict | None, detect_every: int = DETECT_EVERY, detector=None):
        self.cfg = validate_blur_faces_params(params)
        self.detect_every = max(1, int(detect_every))
        self._detector = detector
        self._frame_index = 0
        self._cached_boxes: list[tuple[float, float, float, float]] = []
        self._cached_size: tuple[int, int] | None = None
        self.max_faces = 0

    def _get_detector(self):
        if self._detector is None:
            self._detector = FaceDetector()
        return self._detector

    def __call__(self, img: Image.Image) -> Image.Image:
        import numpy as np

        has_alpha = img.mode in ("RGBA", "LA")
        alpha = img.getchannel("A") if has_alpha else None
        rgb = img.convert("RGB")
        arr_rgb = np.array(rgb, copy=True)
        arr_bgr = arr_rgb[:, :, ::-1].copy()

        size = (rgb.width, rgb.height)
        if self._frame_index % self.detect_every == 0 or self._cached_size != size:
            self._cached_boxes = self._get_detector().detect_bgr(arr_bgr)
            self._cached_size = size
            self.max_faces = max(self.max_faces, len(self._cached_boxes))
        self._frame_index += 1

        if not self._cached_boxes:
            return img.copy()

        anonymize_bgr(arr_bgr, self._cached_boxes, self.cfg)
        out_rgb = arr_bgr[:, :, ::-1]
        out_img = Image.fromarray(out_rgb, mode="RGB")
        if alpha is not None:
            out_img = out_img.convert("RGBA")
            out_img.putalpha(alpha)
        return out_img


def apply_blur_faces(img: Image.Image, params: dict | None, detector=None) -> tuple[Image.Image, int]:
    """Validate parameters and anonymize faces in a single PIL image."""
    anonymizer = FaceAnonymizer(params, detect_every=1, detector=detector)
    result = anonymizer(img)
    return result, anonymizer.max_faces
