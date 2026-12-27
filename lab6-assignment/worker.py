"""Shared reliable consumer loop. Run notifier.py or timetable.py."""
from __future__ import annotations
import logging, os, random, signal, socket, time
from pathlib import Path
from messaging import (QUEUES, MalformedEvent, connect, declare_topology,
                       log_event, parse_event, properties)
from storage import EventStore, EventConflict

def handle_delivery(ch, method, props, body: bytes, *, kind: str, store: EventStore,
                    worker: str, fail_rate: float, sleep=time.sleep) -> None:
    tag = method.delivery_tag
    mid = getattr(props, "message_id", None)
    try:
        event = parse_event(body, mid)
        attempt = (getattr(props, "headers", None) or {}).get("attempt", 0)
        if type(attempt) is not int or not 0 <= attempt <= 2:
            raise MalformedEvent("bad retry counter")
    except MalformedEvent:
        log_event(logging.WARNING, "malformed_to_dlq", worker=worker, kind=kind, message_id=mid)
        ch.basic_nack(delivery_tag=tag, requeue=False)
        return
    try:
        # Do not inject a synthetic failure for a side effect already committed.
        if not store.has(event) and random.random() < fail_rate:
            raise RuntimeError("injected temporary failure")
        inserted = store.apply(event, worker)
    except EventConflict:
        log_event(logging.ERROR, "conflict_to_dlq", worker=worker, kind=kind, message_id=mid)
        ch.basic_nack(delivery_tag=tag, requeue=False)
        return
    except Exception as exc:
        failed = attempt + 1
        if failed >= 3:
            log_event(logging.ERROR, "attempts_exhausted_to_dlq", worker=worker, kind=kind,
                      message_id=mid, attempts=failed, error=type(exc).__name__)
            ch.basic_nack(delivery_tag=tag, requeue=False)
            return
        delay = 2 ** attempt
        log_event(logging.WARNING, "retry", worker=worker, kind=kind, message_id=mid,
                  failed_attempt=failed, next_attempt=failed+1, backoff_seconds=delay,
                  error=type(exc).__name__)
        try:
            sleep(delay)
            # Route ONLY to the failed consumer queue. Republishing to the
            # original topic would create unnecessary work for the other queue.
            ch.basic_publish(exchange="", routing_key=QUEUES[kind], body=body,
                             properties=properties(event, failed), mandatory=True)
        except Exception:
            # Retain original delivery if its replacement is not confirmed.
            ch.basic_nack(delivery_tag=tag, requeue=True)
            return
        ch.basic_ack(delivery_tag=tag)
        return
    log_event(logging.INFO, "handled" if inserted else "duplicate_skipped",
              worker=worker, kind=kind, message_id=mid, exam_id=event["exam_id"])
    ch.basic_ack(delivery_tag=tag)

def run(kind: str) -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    worker = os.getenv("WORKER_ID") or socket.gethostname()
    rate = float(os.getenv("NOTIFIER_FAILURE_RATE", "0.3")) if kind == "notifier" else 0.0
    rate = max(0.0, min(1.0, rate))
    store = EventStore(Path(os.getenv("DATA_DIR", "./data")), kind)
    store.project()  # repair any prior interrupted output projection
    heartbeat = Path(os.getenv("WORKER_HEARTBEAT", "/tmp/worker-health"))
    stopping = False
    def stop(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    backoff = 1.0
    while not stopping:
        conn = None
        try:
            conn = connect()
            ch = conn.channel()
            declare_topology(ch)
            ch.confirm_delivery()
            ch.basic_qos(prefetch_count=1)
            ch.basic_consume(queue=QUEUES[kind], auto_ack=False,
                on_message_callback=lambda c, m, p, body: handle_delivery(
                    c,m,p,body,kind=kind,store=store,worker=worker,fail_rate=rate,
                    sleep=conn.sleep))
            backoff = 1.0
            log_event(logging.INFO, "consumer_ready", kind=kind, worker=worker)
            while not stopping and conn.is_open and ch.is_open:
                heartbeat.touch()
                conn.process_data_events(time_limit=1)
        except Exception as exc:
            log_event(logging.WARNING, "broker_wait", kind=kind, worker=worker, delay=backoff,
                      error=type(exc).__name__)
        finally:
            heartbeat.unlink(missing_ok=True)
            if conn is not None and conn.is_open:
                try:
                    conn.close()
                except Exception:
                    pass
        if not stopping:
            deadline = time.monotonic() + backoff
            while not stopping and time.monotonic() < deadline:
                time.sleep(min(.2, max(0,deadline-time.monotonic())))
            backoff = min(15, backoff*2)

