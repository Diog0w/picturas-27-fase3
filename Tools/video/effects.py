"""Per-frame effects used by the video worker.

Basic PIL effects mirror the existing image microservices, while newly
integrated polymorphic tools (color_grade, blur_faces) import their shared
domain core directly from Tools/utils/ to avoid code duplication and ensure
exact visual parity between images and videos.
"""
import os
import sys

from PIL import Image, ImageEnhance, ImageOps

# Ensure Tools/utils is importable both inside Docker (/app/utils) and on host tests (../utils)
_HERE = os.path.dirname(os.path.abspath(__file__))
_PARENT = os.path.abspath(os.path.join(_HERE, ".."))
if _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)

from utils.blur_faces_core import FaceAnonymizer, InvalidBlurFaces, validate_blur_faces_params
from utils.color_grade_core import InvalidColorGrade, compile_color_grader, validate_color_grade_params


def brightness(img: Image.Image, brightness: float) -> Image.Image:
    return ImageEnhance.Brightness(img).enhance(float(brightness))


def contrast(img: Image.Image, contrastFactor: float) -> Image.Image:
    return ImageEnhance.Contrast(img).enhance(float(contrastFactor))


def saturation(img: Image.Image, saturationFactor: float) -> Image.Image:
    return ImageEnhance.Color(img).enhance(float(saturationFactor))


def rotate(img: Image.Image, degrees: float) -> Image.Image:
    return img.rotate(float(degrees), expand=True)


def resize(img: Image.Image, width: int, height: int) -> Image.Image:
    return img.resize((int(width), int(height)))


def binarization(img: Image.Image, threshold: int) -> Image.Image:
    t = int(threshold)
    gray = ImageOps.grayscale(img).point(lambda x: 0 if x < t else 255)
    return gray.convert("RGB")


def cut(img: Image.Image, left: int, top: int, right: int, bottom: int) -> Image.Image:
    return img.crop((int(left), int(top), int(right), int(bottom)))


def border(img: Image.Image, borderWidth: int, r: int, g: int, b: int) -> Image.Image:
    return ImageOps.expand(img, border=int(borderWidth), fill=(int(r), int(g), int(b)))


def color_grade(img: Image.Image, **params) -> Image.Image:
    return compile_color_grader(params)(img)


def blur_faces(img: Image.Image, **params) -> Image.Image:
    return FaceAnonymizer(params, detect_every=1)(img)


# Effects applied frame by frame
FRAME_EFFECTS = {
    "brightness": brightness,
    "contrast": contrast,
    "saturation": saturation,
    "rotate": rotate,
    "resize": resize,
    "binarization": binarization,
    "cut": cut,
    "border": border,
    "color_grade": color_grade,
    "blur_faces": blur_faces,
}

# Effects that act on time (only meaningful for video)
TIME_EFFECTS = {"trim", "speed"}

SUPPORTED = set(FRAME_EFFECTS) | TIME_EFFECTS


class UnsupportedEffect(Exception):
    pass


def validate_frame_effect_params(tools: list) -> None:
    """Validate parameters of frame effects before decoding starts (fail-fast)."""
    for tool in tools:
        name = tool.get("procedure")
        params = tool.get("params") or {}
        if name == "color_grade":
            validate_color_grade_params(params)
        elif name == "blur_faces":
            validate_blur_faces_params(params)


def prepare_frame_pipeline(tools: list) -> list:
    """Pre-compile stateful/LUT frame effects once per video pass for performance."""
    compiled = []
    for tool in tools:
        name = tool["procedure"]
        if name in TIME_EFFECTS:
            continue
        params = tool.get("params") or {}
        if name == "color_grade":
            compiled.append(compile_color_grader(params))
        elif name == "blur_faces":
            compiled.append(FaceAnonymizer(params))
        else:
            fn = FRAME_EFFECTS.get(name)
            if fn is None:
                raise UnsupportedEffect(f"Effect '{name}' is not available for video")
            compiled.append(lambda img, _fn=fn, _p=params: _fn(img, **_p))
    return compiled


def run_compiled_effects(img: Image.Image, compiled_effects: list) -> Image.Image:
    for fn in compiled_effects:
        img = fn(img)
        if img.mode != "RGB":
            img = img.convert("RGB")
    return img


def apply_frame_effects(img: Image.Image, tools: list) -> Image.Image:
    """Applies the frame effects in `tools`, in the given order."""
    return run_compiled_effects(img, prepare_frame_pipeline(tools))
