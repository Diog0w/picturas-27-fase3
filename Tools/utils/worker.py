"""Production-ready RabbitMQ worker base for image processing microservices.

Fixes the legacy ToolMSG/Rabbit_MQ pitfalls for newly integrated tools:
- Manual acknowledgements after processing (never auto-ack before work finishes).
- Automatic reconnection with bounded backoff on RabbitMQ restarts.
- Correct messageId/correlationId and populated error.msg on failure replies.
- Atomic output writes so failed jobs never leave partial or corrupt files.
- Structured JSON logs and a liveness file for container health checks.
"""
import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import uuid

import pika
from pika.exchange_type import ExchangeType
from PIL import Image, UnidentifiedImageError
import pytz

EXCHANGE = "picturas"
PROJECT_QUEUE = "project_queue"
DEFAULT_MAX_IMAGE_PIXELS = int(os.getenv("MAX_IMAGE_PIXELS", str(40_000_000)))
HEALTH_FILE = Path(os.getenv("WORKER_HEALTH_FILE", "/tmp/worker_healthy"))


class ToolInputError(ValueError):
    """Client/input validation error (invalid parameters or unreadable image)."""

    def __init__(self, message: str, code: int):
        super().__init__(message)
        self.code = code


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(pytz.utc)


def log_event(service: str, level: str, event: str, **fields) -> None:
    payload = {
        "timestamp": utc_now().isoformat(),
        "level": level,
        "service": service,
        "event": event,
        **fields,
    }
    stream = sys.stderr if level in ("ERROR", "CRITICAL") else sys.stdout
    print(json.dumps(payload, default=str), file=stream, flush=True)


def touch_health() -> None:
    try:
        HEALTH_FILE.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def rabbit_credentials() -> tuple[str, int, str, str]:
    host = os.getenv("RABBITMQ_HOST", "rabbitmq")
    port = int(os.getenv("RABBITMQ_PORT", "5672"))
    user = os.getenv("RABBITMQ_USER") or os.getenv("RABBITMQ_USERNAME") or "user"
    password = os.getenv("RABBITMQ_PASS") or os.getenv("RABBITMQ_PASSWORD") or "password"
    return host, port, user, password


def load_image(input_path: str, error_code: int, max_pixels: int = DEFAULT_MAX_IMAGE_PIXELS) -> Image.Image:
    if not input_path or not os.path.isfile(input_path):
        raise ToolInputError("Input image file does not exist", error_code)
    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        with Image.open(input_path) as img:
            if img.width * img.height > max_pixels:
                raise ToolInputError(
                    f"Image exceeds maximum allowed resolution ({max_pixels} pixels)",
                    error_code,
                )
            img.load()
            return img.copy()
    except ToolInputError:
        raise
    except Image.DecompressionBombError as exc:
        raise ToolInputError(f"Image exceeds maximum allowed resolution: {exc}", error_code) from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ToolInputError(f"Unreadable or corrupted image file: {exc}", error_code) from exc


def save_image_atomic(img: Image.Image, output_path: str) -> None:
    target = Path(output_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    ext = target.suffix.lower()
    fmt = {
        ".jpg": "JPEG",
        ".jpeg": "JPEG",
        ".png": "PNG",
        ".webp": "WEBP",
        ".bmp": "BMP",
        ".tiff": "TIFF",
        ".tif": "TIFF",
    }.get(ext, "PNG")

    to_save = img
    if fmt == "JPEG" and to_save.mode not in ("RGB", "L"):
        to_save = to_save.convert("RGB")

    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.stem}-", suffix=ext or ".png", dir=target.parent)
    os.close(fd)
    try:
        to_save.save(tmp_name, format=fmt)
        os.replace(tmp_name, target)
    except BaseException:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass
        raise


class ImageToolWorker:
    """Resilient RabbitMQ worker for a single image processing procedure."""

    def __init__(self, microservice: str, procedure: str, queue_name: str, handler, codes: dict):
        self.microservice = microservice
        self.procedure = procedure
        self.queue_name = queue_name
        self.handler = handler
        self.codes = codes
        self._connection = None
        self._channel = None

    def _connect(self):
        host, port, user, password = rabbit_credentials()
        credentials = pika.PlainCredentials(user, password)
        params = pika.ConnectionParameters(
            host=host,
            port=port,
            virtual_host="/",
            credentials=credentials,
            heartbeat=60,
            blocked_connection_timeout=300,
        )
        delay = 1.0
        while True:
            try:
                conn = pika.BlockingConnection(params)
                ch = conn.channel()
                ch.exchange_declare(exchange=EXCHANGE, exchange_type=ExchangeType.direct, durable=True)
                ch.queue_declare(queue=self.queue_name, durable=True)
                ch.queue_bind(queue=self.queue_name, exchange=EXCHANGE, routing_key=self.queue_name)
                ch.queue_declare(queue=PROJECT_QUEUE, durable=True)
                ch.queue_bind(queue=PROJECT_QUEUE, exchange=EXCHANGE, routing_key=PROJECT_QUEUE)
                ch.basic_qos(prefetch_count=1)
                self._connection = conn
                self._channel = ch
                touch_health()
                log_event(self.microservice, "INFO", "rabbitmq_connected", queue=self.queue_name)
                return
            except pika.exceptions.AMQPConnectionError as exc:
                log_event(
                    self.microservice,
                    "WARNING",
                    "rabbitmq_connect_retry",
                    error=str(exc),
                    retry_in_s=delay,
                )
                time.sleep(delay)
                delay = min(delay * 2, 15.0)

    def _publish(self, payload: dict) -> None:
        self._channel.basic_publish(
            exchange=EXCHANGE,
            routing_key=PROJECT_QUEUE,
            body=json.dumps(payload),
            properties=pika.BasicProperties(delivery_mode=2, content_type="application/json"),
        )

    def _reply_success(self, msg_id: str, started: datetime.datetime, output_uri: str, extra_meta: dict | None = None):
        elapsed_ms = (utc_now() - started).total_seconds() * 1000
        meta = {
            "processingTime": elapsed_ms,
            "microservice": self.microservice,
        }
        if extra_meta:
            meta.update(extra_meta)
        self._publish(
            {
                "messageId": f"{self.procedure}-{uuid.uuid4()}",
                "correlationId": msg_id,
                "timestamp": utc_now().isoformat(),
                "status": "success",
                "output": {
                    "type": "image",
                    "imageURI": output_uri,
                },
                "metadata": meta,
            }
        )

    def _reply_error(self, msg_id: str, started: datetime.datetime, code: int, message: str, input_uri: str):
        elapsed_ms = (utc_now() - started).total_seconds() * 1000
        self._publish(
            {
                "messageId": f"{self.procedure}-{uuid.uuid4()}",
                "correlationId": msg_id,
                "timestamp": utc_now().isoformat(),
                "status": "error",
                "error": {
                    "code": code,
                    "message": message,
                    "msg": message,
                    "details": {"inputFileURI": input_uri},
                },
                "metadata": {
                    "processingTime": elapsed_ms,
                    "microservice": self.microservice,
                },
            }
        )

    def handle_message(self, ch, method, properties, body) -> None:
        started = utc_now()
        touch_health()
        try:
            info = json.loads(body.decode("utf-8"))
            msg_id = info["messageId"]
            procedure = info.get("procedure")
            params = info["parameters"]
            input_uri = params["inputImageURI"]
            output_uri = params["outputImageURI"]
        except (ValueError, KeyError, TypeError) as exc:
            log_event(self.microservice, "WARNING", "malformed_message_discarded", error=str(exc))
            ch.basic_ack(delivery_tag=method.delivery_tag)
            return

        if procedure != self.procedure:
            log_event(
                self.microservice,
                "WARNING",
                "wrong_procedure",
                msg_id=msg_id,
                received=procedure,
                expected=self.procedure,
            )
            self._reply_error(
                msg_id,
                started,
                self.codes["wrong_procedure"],
                f"Procedure '{procedure}' does not match '{self.procedure}'",
                input_uri,
            )
            ch.basic_ack(delivery_tag=method.delivery_tag)
            return

        try:
            extra_meta = self.handler(input_uri, output_uri, params)
            self._reply_success(msg_id, started, output_uri, extra_meta)
            log_event(
                self.microservice,
                "INFO",
                "job_succeeded",
                msg_id=msg_id,
                duration_ms=round((utc_now() - started).total_seconds() * 1000, 1),
            )
        except ToolInputError as exc:
            log_event(
                self.microservice,
                "WARNING",
                "job_rejected",
                msg_id=msg_id,
                code=exc.code,
                error=str(exc),
            )
            self._reply_error(msg_id, started, exc.code, str(exc), input_uri)
        except Exception as exc:  # noqa: BLE001
            log_event(
                self.microservice,
                "ERROR",
                "job_failed",
                msg_id=msg_id,
                error=str(exc),
            )
            self._reply_error(
                msg_id,
                started,
                self.codes["error_processing"],
                f"Failed to process image: {exc}",
                input_uri,
            )
        finally:
            touch_health()
            ch.basic_ack(delivery_tag=method.delivery_tag)

    def run(self) -> None:
        while True:
            try:
                self._connect()
                self._channel.basic_consume(
                    queue=self.queue_name,
                    on_message_callback=self.handle_message,
                    auto_ack=False,
                )
                log_event(self.microservice, "INFO", "worker_ready", queue=self.queue_name)
                self._channel.start_consuming()
            except (
                pika.exceptions.AMQPConnectionError,
                pika.exceptions.StreamLostError,
                pika.exceptions.ChannelClosedByBroker,
            ) as exc:
                log_event(self.microservice, "WARNING", "rabbitmq_disconnected", error=str(exc))
                time.sleep(2.0)
            finally:
                if self._connection and self._connection.is_open:
                    try:
                        self._connection.close()
                    except Exception:  # noqa: BLE001
                        pass
