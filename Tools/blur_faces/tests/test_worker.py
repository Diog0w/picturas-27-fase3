"""Standalone microservice tests for Tools/blur_faces."""
import json
import os
import sys

from PIL import Image

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from blur_faces import CODES, MICROSERVICE, PROCEDURE, QUEUE_NAME, process_image
from utils.worker import ImageToolWorker


class FakeChannel:
    def __init__(self):
        self.published = []
        self.acked = []

    def basic_publish(self, exchange, routing_key, body, properties=None):
        self.published.append((exchange, routing_key, json.loads(body)))

    def basic_ack(self, delivery_tag):
        self.acked.append(delivery_tag)


class FakeMethod:
    def __init__(self, tag):
        self.delivery_tag = tag


def test_blur_faces_microservice_success_invalid_and_corrupt(tmp_path):
    ch = FakeChannel()
    worker = ImageToolWorker(MICROSERVICE, PROCEDURE, QUEUE_NAME, process_image, CODES)
    worker._channel = ch

    src = tmp_path / "src.png"
    dst = tmp_path / "dst.png"
    Image.new("RGB", (128, 128), (120, 140, 160)).save(src)

    # 1) Valid request (real YuNet model loads and runs cleanly)
    worker.handle_message(ch, FakeMethod(1), None, json.dumps({
        "messageId": "bf-ok",
        "procedure": "blur_faces",
        "parameters": {"inputImageURI": str(src), "outputImageURI": str(dst), "mode": "blur", "strength": 5, "padding": 20},
    }).encode())
    assert ch.acked == [1] and dst.is_file()
    reply = ch.published[-1][2]
    assert reply["status"] == "success" and reply["correlationId"] == "bf-ok"
    assert reply["metadata"]["facesDetected"] == 0

    # 2) Invalid parameter
    bad_dst = tmp_path / "bad_out.png"
    worker.handle_message(ch, FakeMethod(2), None, json.dumps({
        "messageId": "bf-bad",
        "procedure": "blur_faces",
        "parameters": {"inputImageURI": str(src), "outputImageURI": str(bad_dst), "mode": "invalid"},
    }).encode())
    assert ch.acked == [1, 2] and not bad_dst.exists()
    err = ch.published[-1][2]
    assert err["status"] == "error" and err["correlationId"] == "bf-bad"
    assert err["error"]["code"] == CODES["invalid_params"]
    assert err["error"]["msg"]

    # 3) Missing input image
    worker.handle_message(ch, FakeMethod(3), None, json.dumps({
        "messageId": "bf-missing",
        "procedure": "blur_faces",
        "parameters": {"inputImageURI": str(tmp_path / "missing.png"), "outputImageURI": str(bad_dst), "mode": "blur"},
    }).encode())
    assert ch.acked == [1, 2, 3]
    err2 = ch.published[-1][2]
    assert err2["status"] == "error" and err2["error"]["code"] == CODES["invalid_image"]
