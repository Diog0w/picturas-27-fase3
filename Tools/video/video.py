"""PictuRAS video microservice (RabbitMQ worker).

Receives the video and the whole effect pipeline in a single message,
processes it with video_processor and replies to the projects orchestrator on
project_queue. Progress is sent straight to the WebSocket gateway (ws_queue),
as a percentage.

Unlike the legacy image tools, the message is only acknowledged after the job
ends, and the worker automatically reconnects if RabbitMQ restarts.
"""
import datetime
import json
import os
import time
import uuid

import pika
import pytz
from pika.exchange_type import ExchangeType

from effects import InvalidBlurFaces, InvalidColorGrade, UnsupportedEffect
from frame_extraction import InvalidExtraction
from silence_removal import InvalidSilenceRemoval
from utils.worker import log_event, rabbit_credentials, touch_health
from video_processor import InvalidSpeed, InvalidTrim, InvalidVideo, process_video

EXCHANGE = "picturas"
VIDEO_QUEUE = "video_queue"
PROJECT_QUEUE = "project_queue"
WS_QUEUE = "ws_queue"
MICROSERVICE = "picturas-video-tool-ms"

CODES = {
    "wrong_procedure": 2000,
    "error_processing": 2001,
    "unsupported_effect": 2002,
    "invalid_trim": 2003,
    "invalid_video": 2004,
    "invalid_speed": 2005,
    "invalid_color_grade": 2006,
    "invalid_blur_faces": 2007,
    "invalid_silence_removal": 2008,
    "invalid_extraction": 2009,
}


def now():
    return datetime.datetime.now(pytz.utc)


class VideoWorker:
    def __init__(self):
        self._connection = None
        self._channel = None

    def _connect(self):
        host, port, user, password = rabbit_credentials()
        credentials = pika.PlainCredentials(user, password)
        params = pika.ConnectionParameters(
            host, port, "/", credentials,
            # processing a video blocks this thread for minutes; without a
            # heartbeat the broker does not drop the connection midway
            heartbeat=0,
        )
        delay = 1.0
        while True:
            try:
                conn = pika.BlockingConnection(params)
                ch = conn.channel()
                ch.exchange_declare(exchange=EXCHANGE,
                                    exchange_type=ExchangeType.direct, durable=True)
                ch.queue_declare(queue=VIDEO_QUEUE, durable=True)
                ch.queue_bind(queue=VIDEO_QUEUE, exchange=EXCHANGE, routing_key=VIDEO_QUEUE)
                # one video at a time per replica; parallelism comes from replicas
                ch.basic_qos(prefetch_count=1)
                self._connection = conn
                self._channel = ch
                touch_health()
                log_event(MICROSERVICE, "INFO", "rabbitmq_connected", queue=VIDEO_QUEUE)
                return
            except pika.exceptions.AMQPConnectionError as exc:
                log_event(MICROSERVICE, "WARNING", "rabbitmq_connect_retry",
                          error=str(exc), retry_in_s=delay)
                time.sleep(delay)
                delay = min(delay * 2, 15.0)

    def _publish(self, queue, msg):
        self._channel.basic_publish(exchange=EXCHANGE, routing_key=queue,
                                    body=json.dumps(msg))

    def _reply_success(self, msg_id, started, output_uri, video_info):
        output = {"type": video_info.get("output_type", "video"),
                  "imageURI": video_info.get("output_path", output_uri)}
        if output["type"] == "frames":
            output["frames"] = video_info["frames"]
        self._publish(PROJECT_QUEUE, {
            "messageId": f"video-{uuid.uuid4()}",
            "correlationId": msg_id,
            "timestamp": now().isoformat(),
            "status": "success",
            "output": output,
            "metadata": {
                "processingTime": (now() - started).total_seconds() * 1000,
                "microservice": MICROSERVICE,
                "video": video_info,
            },
        })

    def _reply_error(self, msg_id, started, code, message, input_uri):
        self._publish(PROJECT_QUEUE, {
            "messageId": f"video-{uuid.uuid4()}",
            "correlationId": msg_id,
            "timestamp": now().isoformat(),
            "status": "error",
            "error": {
                "code": code,
                "message": message,
                "msg": message,  # the orchestrator reads error.msg
                "details": {"inputFileURI": input_uri},
            },
            "metadata": {
                "processingTime": (now() - started).total_seconds() * 1000,
                "microservice": MICROSERVICE,
            },
        })

    def _progress(self, progress, preview, percent):
        touch_health()
        if not progress or not progress.get("user"):
            return
        self._publish(WS_QUEUE, {
            "messageId": f"update-client-video-progress-{uuid.uuid4()}",
            "timestamp": now().isoformat(),
            "status": "success",
            "user": progress["user"],
            "projectId": progress.get("projectId"),
            "imgId": progress.get("imgId"),
            "preview": bool(preview),
            "percent": percent,
        })

    def callback(self, ch, method, properties, body):
        started = now()
        touch_health()
        info = {}
        try:
            info = json.loads(body.decode())
            msg_id = info["messageId"]
            params = info["parameters"]
            input_uri = params["inputImageURI"]
            output_uri = params["outputImageURI"]
            tools = params.get("tools") or []
            preview = bool(params.get("preview"))
            progress = params.get("progress") or {}
        except (ValueError, KeyError) as e:
            log_event(MICROSERVICE, "WARNING", "malformed_message_discarded", error=str(e))
            ch.basic_ack(delivery_tag=method.delivery_tag)
            return

        log_event(
            MICROSERVICE,
            "INFO",
            "job_started",
            msg_id=msg_id,
            preview=preview,
            tools=[t.get("procedure") for t in tools],
        )

        if info.get("procedure") != "video":
            self._reply_error(msg_id, started, CODES["wrong_procedure"],
                              "The procedure received does not fit into this tool", input_uri)
        else:
            try:
                result = process_video(
                    input_uri, output_uri, tools, preview=preview,
                    progress_cb=lambda pct: self._progress(progress, preview, pct),
                )
                self._reply_success(msg_id, started, output_uri, result)
                log_event(
                    MICROSERVICE,
                    "INFO",
                    "job_succeeded",
                    msg_id=msg_id,
                    frames=result.get("frames"),
                    duration_s=round((now() - started).total_seconds(), 2),
                )
            except UnsupportedEffect as e:
                log_event(MICROSERVICE, "WARNING", "job_rejected", msg_id=msg_id, error=str(e))
                self._reply_error(msg_id, started, CODES["unsupported_effect"], str(e), input_uri)
            except InvalidTrim as e:
                log_event(MICROSERVICE, "WARNING", "job_rejected", msg_id=msg_id, error=str(e))
                self._reply_error(msg_id, started, CODES["invalid_trim"], str(e), input_uri)
            except InvalidSpeed as e:
                log_event(MICROSERVICE, "WARNING", "job_rejected", msg_id=msg_id, error=str(e))
                self._reply_error(msg_id, started, CODES["invalid_speed"], str(e), input_uri)
            except InvalidColorGrade as e:
                log_event(MICROSERVICE, "WARNING", "job_rejected", msg_id=msg_id, error=str(e))
                self._reply_error(msg_id, started, CODES["invalid_color_grade"], str(e), input_uri)
            except InvalidBlurFaces as e:
                log_event(MICROSERVICE, "WARNING", "job_rejected", msg_id=msg_id, error=str(e))
                self._reply_error(msg_id, started, CODES["invalid_blur_faces"], str(e), input_uri)
            except InvalidSilenceRemoval as e:
                log_event(MICROSERVICE, "WARNING", "job_rejected", msg_id=msg_id, error=str(e))
                self._reply_error(msg_id, started, CODES["invalid_silence_removal"], str(e), input_uri)
            except InvalidExtraction as e:
                log_event(MICROSERVICE, "WARNING", "job_rejected", msg_id=msg_id, error=str(e))
                self._reply_error(msg_id, started, CODES["invalid_extraction"], str(e), input_uri)
            except InvalidVideo as e:
                log_event(MICROSERVICE, "WARNING", "job_rejected", msg_id=msg_id, error=str(e))
                self._reply_error(msg_id, started, CODES["invalid_video"], str(e), input_uri)
            except Exception as e:  # noqa: BLE001 - any other failure is reported
                log_event(MICROSERVICE, "ERROR", "job_failed", msg_id=msg_id, error=str(e))
                self._reply_error(msg_id, started, CODES["error_processing"], str(e), input_uri)

        # manual ack only at the end
        touch_health()
        ch.basic_ack(delivery_tag=method.delivery_tag)

    def run(self):
        while True:
            try:
                self._connect()
                self._channel.basic_consume(queue=VIDEO_QUEUE, on_message_callback=self.callback,
                                            auto_ack=False)
                log_event(MICROSERVICE, "INFO", "worker_ready", queue=VIDEO_QUEUE)
                self._channel.start_consuming()
            except (
                pika.exceptions.AMQPConnectionError,
                pika.exceptions.StreamLostError,
                pika.exceptions.ChannelClosedByBroker,
            ) as exc:
                log_event(MICROSERVICE, "WARNING", "rabbitmq_disconnected", error=str(exc))
                time.sleep(2.0)
            finally:
                if self._connection and self._connection.is_open:
                    try:
                        self._connection.close()
                    except Exception:  # noqa: BLE001
                        pass


if __name__ == "__main__":
    VideoWorker().run()
