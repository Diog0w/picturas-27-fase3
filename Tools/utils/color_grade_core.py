"""Shared advanced color grading engine (presets + 3D .cube LUTs + gamma).

Used by both the image microservice (Tools/color_grade) and the video worker
(Tools/video) so that image and video outputs match identically without code
duplication.

Adapted from Phase 1 specifications and code of groups PL3-G7 (UC-VID-005,
3D .cube LUT validation and presets) and PL1-G7 (UC-VID-002, advanced color
grading).
"""
from functools import lru_cache
import math
import os
from typing import Callable

from PIL import Image, ImageEnhance, ImageFilter

ALLOWED_LUT_SIZES = (17, 33, 65)
MAX_LUT_BYTES = int(os.getenv("COLOR_GRADE_MAX_LUT_BYTES", str(1_572_864)))  # 1.5 MB
MIN_INTENSITY = 0.0
MAX_INTENSITY = 100.0
MIN_GAMMA = 0.2
MAX_GAMMA = 3.0

PRESETS = (
    "none",
    "cinematic",
    "warm",
    "cool",
    "vintage",
    "sepia",
    "bw",
    "high_contrast",
)

SEPIA_MATRIX = (
    0.393, 0.769, 0.189, 0.0,
    0.349, 0.686, 0.168, 0.0,
    0.272, 0.534, 0.131, 0.0,
)


class InvalidColorGrade(ValueError):
    """Invalid color grading parameters or malformed/unsupported 3D .cube LUT."""


def _clamp01(value: float) -> float:
    return 0.0 if value < 0.0 else (1.0 if value > 1.0 else value)


def _finite_number(value, name: str, lo: float, hi: float) -> float:
    if isinstance(value, bool):
        raise InvalidColorGrade(f"Parameter '{name}' must be a number")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise InvalidColorGrade(f"Parameter '{name}' must be a number") from exc
    if not math.isfinite(num):
        raise InvalidColorGrade(f"Parameter '{name}' must be finite")
    if num < lo or num > hi:
        raise InvalidColorGrade(f"Parameter '{name}' must be between {lo:g} and {hi:g}")
    return num


def parse_cube_lut(text: str, max_bytes: int = MAX_LUT_BYTES) -> tuple[int, list[float]]:
    """Validate and parse an Adobe/Iridas 3D .cube LUT into a Pillow table.

    Rules (adapted from PL3-G7/REQ-VID-COL-009):
    - UTF-8 text within max_bytes.
    - Rejects 1D LUTs (LUT_1D_SIZE).
    - Requires LUT_3D_SIZE in (17, 33, 65) before data rows.
    - Only default DOMAIN_MIN 0 0 0 and DOMAIN_MAX 1 1 1 are accepted.
    - Exactly N^3 rows of 3 finite floats in [0.0, 1.0].
    """
    if not isinstance(text, str):
        raise InvalidColorGrade("LUT content must be a UTF-8 string")
    raw_bytes = text.encode("utf-8")
    if len(raw_bytes) > max_bytes:
        raise InvalidColorGrade(
            f"LUT file exceeds maximum allowed size ({max_bytes // 1024} KB)"
        )

    size = None
    table: list[float] = []

    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue

        parts = line.split()
        head = parts[0].upper()

        if head == "TITLE":
            continue
        if head == "LUT_1D_SIZE":
            raise InvalidColorGrade("1D LUT files are not supported; provide a 3D .cube LUT")
        if head == "LUT_3D_SIZE":
            if size is not None:
                raise InvalidColorGrade(f"Line {lineno}: duplicate LUT_3D_SIZE header")
            if len(parts) != 2:
                raise InvalidColorGrade(f"Line {lineno}: invalid LUT_3D_SIZE header")
            try:
                size = int(parts[1])
            except ValueError as exc:
                raise InvalidColorGrade(f"Line {lineno}: invalid LUT_3D_SIZE value") from exc
            if size not in ALLOWED_LUT_SIZES:
                raise InvalidColorGrade(
                    f"Unsupported 3D LUT grid size {size} (supported: 17, 33, 65)"
                )
            continue
        if head in ("DOMAIN_MIN", "DOMAIN_MAX"):
            expected = [0.0, 0.0, 0.0] if head == "DOMAIN_MIN" else [1.0, 1.0, 1.0]
            if len(parts) != 4:
                raise InvalidColorGrade(f"Line {lineno}: invalid {head} header")
            try:
                nums = [float(p) for p in parts[1:]]
            except ValueError as exc:
                raise InvalidColorGrade(f"Line {lineno}: invalid {head} value") from exc
            if any(not math.isfinite(n) for n in nums) or nums != expected:
                raise InvalidColorGrade(
                    f"Line {lineno}: only default {head} {' '.join(str(int(v)) for v in expected)} is supported"
                )
            continue

        if size is None:
            raise InvalidColorGrade("Missing LUT_3D_SIZE header before LUT data")
        if len(parts) != 3:
            raise InvalidColorGrade(f"Line {lineno}: expected 3 RGB values")
        try:
            rgb = [float(p) for p in parts]
        except ValueError as exc:
            raise InvalidColorGrade(f"Line {lineno}: non-numeric LUT entry") from exc
        if any(not math.isfinite(v) or v < 0.0 or v > 1.0 for v in rgb):
            raise InvalidColorGrade(f"Line {lineno}: LUT values must be finite numbers in [0.0, 1.0]")
        table.extend(rgb)

    if size is None:
        raise InvalidColorGrade("Missing LUT_3D_SIZE header")
    expected_entries = size ** 3
    found_entries = len(table) // 3
    if found_entries != expected_entries:
        raise InvalidColorGrade(
            f"Expected {expected_entries} RGB entries for {size}^3 LUT, found {found_entries}"
        )
    return size, table


def validate_color_grade_params(params: dict) -> dict:
    """Validate and normalize color grading parameters."""
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise InvalidColorGrade("Color grade parameters must be an object")

    preset = params.get("preset", "none")
    if preset is None or preset == "":
        preset = "none"
    if not isinstance(preset, str) or preset not in PRESETS:
        raise InvalidColorGrade(
            f"Unknown preset '{preset}'. Accepted: {', '.join(PRESETS)}"
        )

    intensity = _finite_number(
        params.get("intensity", 100.0), "intensity", MIN_INTENSITY, MAX_INTENSITY
    )
    gamma = _finite_number(params.get("gamma", 1.0), "gamma", MIN_GAMMA, MAX_GAMMA)

    lut_content = params.get("lutContent")
    parsed_lut = None
    if lut_content is not None and lut_content != "":
        parsed_lut = parse_cube_lut(lut_content)

    lut_name = params.get("lutName")
    if lut_name is not None and not isinstance(lut_name, str):
        raise InvalidColorGrade("Parameter 'lutName' must be a string")

    return {
        "preset": preset,
        "intensity": intensity,
        "gamma": gamma,
        "lutContent": lut_content or None,
        "lutName": (lut_name or "").strip()[:120] or None,
        "_parsed_lut": parsed_lut,
    }


@lru_cache(maxsize=8)
def _preset_lut(name: str) -> ImageFilter.Color3DLUT:
    """Deterministic built-in 17^3 3D LUTs for cinema/stylized presets."""
    if name == "cinematic":
        def fn(r, g, b):
            lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
            # Teal shadows, warm amber highlights, mild S-curve contrast
            r2 = r + 0.09 * (lum - 0.35)
            g2 = g + 0.02 * (0.5 - abs(lum - 0.5))
            b2 = b + 0.11 * (0.55 - lum)
            # Gentle S-curve
            r2 = _clamp01(0.5 + (r2 - 0.5) * 1.12)
            g2 = _clamp01(0.5 + (g2 - 0.5) * 1.08)
            b2 = _clamp01(0.5 + (b2 - 0.5) * 1.10)
            return r2, g2, b2
        return ImageFilter.Color3DLUT.generate(17, fn)

    if name == "warm":
        def fn(r, g, b):
            return (
                _clamp01(r * 1.09 + 0.02),
                _clamp01(g * 1.02 + 0.005),
                _clamp01(b * 0.86),
            )
        return ImageFilter.Color3DLUT.generate(17, fn)

    if name == "cool":
        def fn(r, g, b):
            return (
                _clamp01(r * 0.88),
                _clamp01(g * 1.01),
                _clamp01(b * 1.12 + 0.02),
            )
        return ImageFilter.Color3DLUT.generate(17, fn)

    if name == "vintage":
        def fn(r, g, b):
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            # Desaturate slightly, lift shadows, warm highlights
            r2 = 0.78 * r + 0.22 * lum
            g2 = 0.78 * g + 0.22 * lum
            b2 = 0.78 * b + 0.22 * lum
            return (
                _clamp01(0.06 + r2 * 0.92 + 0.03 * lum),
                _clamp01(0.05 + g2 * 0.90),
                _clamp01(0.08 + b2 * 0.82),
            )
        return ImageFilter.Color3DLUT.generate(17, fn)

    raise InvalidColorGrade(f"No built-in 3D LUT for preset '{name}'")


def _gamma_table(gamma: float) -> list[int]:
    inv = 1.0 / gamma
    channel = [min(255, max(0, round(((i / 255.0) ** inv) * 255.0))) for i in range(256)]
    return channel * 3


def compile_color_grader(params: dict) -> Callable[[Image.Image], Image.Image]:
    """Validate parameters and pre-compile LUTs once for fast repeated application."""
    cfg = validate_color_grade_params(params)
    preset = cfg["preset"]
    intensity = cfg["intensity"] / 100.0
    gamma = cfg["gamma"]
    gamma_lut = _gamma_table(gamma) if abs(gamma - 1.0) > 1e-6 else None
    preset_lut = _preset_lut(preset) if preset in ("cinematic", "warm", "cool", "vintage") else None
    custom_lut = None
    if cfg["_parsed_lut"] is not None:
        size, table = cfg["_parsed_lut"]
        custom_lut = ImageFilter.Color3DLUT(size, table)

    def apply(img: Image.Image) -> Image.Image:
        has_alpha = img.mode in ("RGBA", "LA")
        alpha = img.getchannel("A") if has_alpha else None
        base_rgb = img.convert("RGB")

        if intensity <= 0.0 or (preset == "none" and custom_lut is None and gamma_lut is None):
            return img.copy()

        graded = base_rgb
        if gamma_lut is not None:
            graded = graded.point(gamma_lut)

        if preset == "sepia":
            graded = graded.convert("RGB", SEPIA_MATRIX)
        elif preset == "bw":
            graded = graded.convert("L").convert("RGB")
        elif preset == "high_contrast":
            graded = ImageEnhance.Contrast(graded).enhance(1.45)
            graded = ImageEnhance.Color(graded).enhance(1.15)
        elif preset_lut is not None:
            graded = graded.filter(preset_lut)

        if custom_lut is not None:
            graded = graded.filter(custom_lut)

        if intensity < 1.0:
            graded = Image.blend(base_rgb, graded, intensity)

        if alpha is not None:
            graded = graded.convert("RGBA")
            graded.putalpha(alpha)
        return graded

    return apply


def apply_color_grade(img: Image.Image, params: dict) -> Image.Image:
    """Validate and apply advanced color grading to a single PIL Image."""
    return compile_color_grader(params)(img)
