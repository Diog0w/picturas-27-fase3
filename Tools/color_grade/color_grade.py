"""PictuRAS advanced color grading image microservice (RabbitMQ worker).

Applies presets, gamma and 3D .cube LUTs to images via the shared
utils.color_grade_core module (polymorphic parity with video_tool).
"""
from utils.color_grade_core import InvalidColorGrade, apply_color_grade
from utils.worker import ImageToolWorker, ToolInputError, load_image, save_image_atomic

MICROSERVICE = "picturas-color-grade-tool-ms"
PROCEDURE = "color_grade"
QUEUE_NAME = "color_grade_queue"

CODES = {
    "wrong_procedure": 2600,
    "error_processing": 2601,
    "invalid_image": 2602,
    "invalid_params": 2603,
}


def process_image(input_uri: str, output_uri: str, params: dict) -> dict:
    img = load_image(input_uri, CODES["invalid_image"])
    try:
        graded = apply_color_grade(img, params)
    except InvalidColorGrade as exc:
        raise ToolInputError(str(exc), CODES["invalid_params"]) from exc
    save_image_atomic(graded, output_uri)
    return {"preset": params.get("preset", "none"), "hasLut": bool(params.get("lutContent"))}


def main() -> None:
    worker = ImageToolWorker(
        microservice=MICROSERVICE,
        procedure=PROCEDURE,
        queue_name=QUEUE_NAME,
        handler=process_image,
        codes=CODES,
    )
    worker.run()


if __name__ == "__main__":
    main()
