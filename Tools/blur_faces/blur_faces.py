"""PictuRAS face anonymization image microservice (RabbitMQ worker).

Detects faces locally using OpenCV YuNet ONNX and applies Gaussian blur or
pixelation via utils.blur_faces_core (polymorphic parity with video_tool).
"""
from utils.blur_faces_core import FaceDetector, InvalidBlurFaces, apply_blur_faces
from utils.worker import ImageToolWorker, ToolInputError, load_image, save_image_atomic

MICROSERVICE = "picturas-blur-faces-tool-ms"
PROCEDURE = "blur_faces"
QUEUE_NAME = "blur_faces_queue"

CODES = {
    "wrong_procedure": 2500,
    "error_processing": 2501,
    "invalid_image": 2502,
    "invalid_params": 2503,
}

_DETECTOR: FaceDetector | None = None


def _get_detector() -> FaceDetector:
    global _DETECTOR
    if _DETECTOR is None:
        _DETECTOR = FaceDetector()
    return _DETECTOR


def process_image(input_uri: str, output_uri: str, params: dict) -> dict:
    img = load_image(input_uri, CODES["invalid_image"])
    try:
        out_img, faces = apply_blur_faces(img, params, detector=_get_detector())
    except InvalidBlurFaces as exc:
        raise ToolInputError(str(exc), CODES["invalid_params"]) from exc
    save_image_atomic(out_img, output_uri)
    return {"facesDetected": faces, "mode": params.get("mode", "blur")}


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
