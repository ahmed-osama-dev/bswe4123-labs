"""RabbitMQ topology and best-effort, confirmed event publication for the lab."""
from __future__ import annotations
import asyncio, json, logging, os, uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

EXCHANGE = "exams.events"
ROUTING_KEY = "exam.scheduled"
DEAD_EXCHANGE = "exams.dead"
QUEUES = {"notifier": "notifier.exam.scheduled", "timetable": "timetable.exam.scheduled"}
logger = logging.getLogger("exam-events")
if not logger.handlers:  # uvicorn does not configure this logger
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

class MalformedEvent(ValueError):
    pass

def log_event(level: int, action: str, **fields: Any) -> None:
    logger.log(level, json.dumps({"action": action, **fields}, default=str, ensure_ascii=False))

def event_from_schedule(result: dict) -> dict:
    # Stable across retries of the same booking, even if the original reply was lost.
    exam_id = result["exam_id"]
    booking_id = result["booking"]["booking_id"]
    mid = str(uuid.uuid5(uuid.NAMESPACE_URL, "bswe4123/exam.scheduled/" + booking_id))
    return {"event": ROUTING_KEY, "message_id": mid, "exam_id": exam_id,
            "course_code": result["course_code"], "day": result["day"],
            "start_hour": result["start_hour"], "end_hour": result["end_hour"],
            "students_count": result["students_count"], "room_id": result["room"]["id"],
            "booking_id": booking_id}

def parse_event(body: bytes, mid: str | None) -> dict:
    try:
        value = json.loads(body)
        if not isinstance(value, dict) or value.get("event") != ROUTING_KEY:
            raise ValueError("unsupported event")
        if not isinstance(mid, str) or not mid or value.get("message_id") != mid:
            raise ValueError("missing/mismatched message_id")
        for name in ("exam_id", "course_code", "room_id", "booking_id"):
            if not isinstance(value.get(name), str) or not value[name]:
                raise ValueError(f"missing {name}")
        date.fromisoformat(value["day"])
        start, end, count = (value[x] for x in ("start_hour", "end_hour", "students_count"))
        if any(type(n) is not int for n in (start, end, count)) or not (8 <= start < end <= 20 and 1 <= count <= 500):
            raise ValueError("invalid exam fields")
        return value
    except (ValueError, TypeError, KeyError, UnicodeError) as exc:
        raise MalformedEvent(str(exc)) from exc

def connect():
    import pika
    params = pika.URLParameters(os.getenv("RABBITMQ_URL", "amqp://guest:guest@127.0.0.1:5672/%2F"))
    params.socket_timeout = float(os.getenv("RABBIT_SOCKET_TIMEOUT", "2"))
    params.stack_timeout = float(os.getenv("RABBIT_STACK_TIMEOUT", "5"))
    params.connection_attempts = 1
    params.blocked_connection_timeout = 5
    params.heartbeat = 30
    return pika.BlockingConnection(params)

def declare_topology(channel) -> None:
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.exchange_declare(exchange=DEAD_EXCHANGE, exchange_type="direct", durable=True)
    for kind, queue in QUEUES.items():
        dead = f"{kind}.dead"
        channel.queue_declare(queue=dead, durable=True)
        channel.queue_bind(queue=dead, exchange=DEAD_EXCHANGE, routing_key=kind)
        channel.queue_declare(queue=queue, durable=True,
                              arguments={"x-dead-letter-exchange": DEAD_EXCHANGE,
                                         "x-dead-letter-routing-key": kind})
        channel.queue_bind(queue=queue, exchange=EXCHANGE, routing_key=ROUTING_KEY)

def properties(event: dict, attempts: int = 0):
    import pika
    return pika.BasicProperties(content_type="application/json", delivery_mode=2,
                                message_id=event["message_id"], type=ROUTING_KEY,
                                headers={"attempt": attempts})

def publish_event(event: dict) -> None:
    conn = connect()
    try:
        ch = conn.channel()
        # Declaring both durable bindings before publication means stopped
        # consumers do not miss messages just because they haven't started.
        declare_topology(ch)
        ch.confirm_delivery()
        ch.basic_publish(exchange=EXCHANGE, routing_key=ROUTING_KEY,
                         body=json.dumps(event).encode("utf-8"), properties=properties(event),
                         mandatory=True)
        log_event(logging.INFO, "event_published", message_id=event["message_id"], exam_id=event["exam_id"])
    finally:
        if conn.is_open:
            conn.close()

class BackgroundPublisher:
    """Accept an event synchronously; isolate network work from HTTP responses.

    A broker outage is logged, not a failed exam. This is intentionally
    best-effort at scheduler level; it is NOT a durable transactional outbox.
    """
    def __init__(self) -> None:
        self.pending: set[asyncio.Task] = set()
        self.limit: asyncio.Semaphore | None = None

    def enqueue(self, event: dict) -> None:
        if self.limit is None:
            self.limit = asyncio.Semaphore(4)
        task = asyncio.create_task(self._send(event))
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    async def _send(self, event: dict) -> None:
        try:
            assert self.limit is not None
            async with self.limit:
                await asyncio.to_thread(publish_event, event)
        except Exception as exc:
            # Do not log broker URLs or credentials.
            log_event(logging.ERROR, "event_publish_failed", message_id=event["message_id"],
                      exam_id=event["exam_id"], error=type(exc).__name__)

    async def drain(self) -> None:
        if self.pending:
            await asyncio.gather(*list(self.pending), return_exceptions=True)
