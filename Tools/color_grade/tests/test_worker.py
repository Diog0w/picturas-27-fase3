"""Standalone microservice tests for Tools/color_grade."""
import json
import os
import sys

from PIL import Image

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from color_grade import CODES, MICROSERVICE, PROCEDURE, QUEUE_NAME, process_image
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


def test_color_grade_microservice_success_corrupt_and_wrong_procedure(tmp_path):
    ch = FakeChannel()
    worker = ImageToolWorker(MICROSERVICE, PROCEDURE, QUEUE_NAME, process_image, CODES)
    worker._channel = ch

    src = tmp_path / "src.png"
    dst = tmp_path / "dst.png"
    Image.new("RGB", (64, 64), (180, 100, 60)).save(src)

    # 1) Valid request
    worker.handle_message(ch, FakeMethod(1), None, json.dumps({
        "messageId": "cg-ok",
        "procedure": "color_grade",
        "parameters": {"inputImageURI": str(src), "outputImageURI": str(dst), "preset": "cinematic", "intensity": 90, "gamma": 1.1},
    }).encode())
    assert ch.acked == [1] and dst.is_file()
    assert ch.published[-1][2]["status"] == "success"
    assert ch.published[-1][2]["correlationId"] == "cg-ok"

    # 2) Corrupt image
    bad_src = tmp_path / "corrupt.png"
    bad_src.write_bytes(b"not an image")
    bad_dst = tmp_path / "corrupt_out.png"
    worker.handle_message(ch, FakeMethod(2), None, json.dumps({
        "messageId": "cg-bad-img",
        "procedure": "color_grade",
        "parameters": {"inputImageURI": str(bad_src), "outputImageURI": str(bad_dst), "preset": "sepia"},
    }).encode())
    assert ch.acked == [1, 2] and not bad_dst.exists()
    err = ch.published[-1][2]
    assert err["status"] == "error" and err["correlationId"] == "cg-bad-img"
    assert err["error"]["code"] == CODES["invalid_image"]
    assert err["error"]["msg"]

    # 3) Wrong procedure
    worker.handle_message(ch, FakeMethod(3), None, json.dumps({
        "messageId": "cg-wrong",
        "procedure": "border",
        "parameters": {"inputImageURI": str(src), "outputImageURI": str(dst)},
    }).encode())
    assert ch.acked == [1, 2, 3]
    err2 = ch.published[-1][2]
    assert err2["status"] == "error" and err2["error"]["code"] == CODES["wrong_procedure"]
