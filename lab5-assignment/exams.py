import argparse
import csv
import datetime as dt
import hashlib
import json
import logging
import math
import os
import re
import sys
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import httpx


DEFAULT_SCHEDULER_URL = os.getenv("EXAM_SCHEDULER_URL", "http://127.0.0.1:8001")
DEFAULT_TIMEOUT = float(os.getenv("CLIENT_REQUEST_TIMEOUT", "3.0"))
DEFAULT_MAX_RETRIES = int(os.getenv("CLIENT_MAX_RETRIES", "2"))
DEFAULT_LOG_FILE = os.getenv("CLIENT_LOG_FILE", "exams_client.log")


def configure_json_logger(log_file: str) -> logging.Logger:
    logger = logging.getLogger("exams-client")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.propagate = False

    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    return logger


def log_event(
    logger: logging.Logger,
    level: int,
    message: str,
    *,
    request_id: str,
    **fields: Any,
) -> None:
    record: Dict[str, Any] = {
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        "level": logging.getLevelName(level),
        "service": "exams-client",
        "request_id": request_id,
        "message": message,
    }
    for k, v in fields.items():
        if v is not None:
            record[k] = v
    logger.log(level, json.dumps(record, ensure_ascii=False))


def validate_exam_fields(payload: Dict[str, Any]) -> List[str]:
    errors: List[str] = []

    exam_id = str(payload.get("id", "")).strip()
    if not re.match(r"^E\d{3,}$", exam_id):
        errors.append("id: must start with 'E' followed by at least 3 digits")

    course_code = str(payload.get("course_code", "")).strip()
    if not re.match(r"^[A-Z]{2,4}\d{3}$", course_code):
        errors.append("course_code: must be 2-4 uppercase letters followed by 3 digits")

    raw_day = payload.get("day")
    parsed_day: Optional[dt.date] = None
    if isinstance(raw_day, dt.date):
        parsed_day = raw_day
    elif isinstance(raw_day, str) and raw_day.strip():
        try:
            parsed_day = dt.date.fromisoformat(raw_day.strip())
        except ValueError:
            errors.append("day: must be a valid ISO date (YYYY-MM-DD)")
    else:
        errors.append("day: required date (YYYY-MM-DD)")

    if parsed_day is not None and parsed_day < dt.date.today():
        errors.append("day: exam day cannot be in the past")

    start_hour: Optional[int] = None
    end_hour: Optional[int] = None

    try:
        start_hour = int(payload.get("start_hour"))
        if not (8 <= start_hour <= 20):
            errors.append("start_hour: must be between 8 and 20")
    except (TypeError, ValueError):
        errors.append("start_hour: must be an integer between 8 and 20")

    try:
        end_hour = int(payload.get("end_hour"))
        if not (8 <= end_hour <= 20):
            errors.append("end_hour: must be between 8 and 20")
    except (TypeError, ValueError):
        errors.append("end_hour: must be an integer between 8 and 20")

    if start_hour is not None and end_hour is not None and end_hour <= start_hour:
        errors.append("end_hour: must be greater than start_hour")

    try:
        students_count = int(payload.get("students_count"))
        if not (1 <= students_count <= 500):
            errors.append("students_count: must be between 1 and 500")
    except (TypeError, ValueError):
        errors.append("students_count: must be an integer between 1 and 500")

    return errors


def derive_batch_idempotency_key(exam_id: str) -> str:
    digest = hashlib.sha256(f"batch-exam:{exam_id.strip()}".encode("utf-8")).hexdigest()[:24]
    return f"idem-{exam_id.strip()}-{digest}"


def extract_validation_problems(data: Any) -> List[str]:
    problems: List[str] = []
    if isinstance(data, dict):
        detail = data.get("detail")
        if isinstance(detail, list):
            for item in detail:
                if isinstance(item, dict):
                    loc = ".".join(str(x) for x in item.get("loc", []) if x != "body")
                    msg = str(item.get("msg", "invalid value"))
                    problems.append(f"{loc}: {msg}" if loc else msg)
                else:
                    problems.append(str(item))
        elif isinstance(detail, dict):
            msg = detail.get("message") or detail.get("code") or json.dumps(detail)
            problems.append(str(msg))
        elif detail:
            problems.append(str(detail))
        elif data.get("message"):
            problems.append(str(data["message"]))
    return problems or ["validation failed"]


def percentile(values: List[float], p: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    k = max(0, math.ceil((p / 100.0) * len(ordered)) - 1)
    return round(ordered[k], 2)


def send_with_policy(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    logger: logging.Logger,
    request_id: str,
    timeout: float,
    max_retries: int,
    idempotency_key: Optional[str] = None,
    json_body: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[httpx.Response], Optional[str], float]:
    method_upper = method.upper()
    can_retry = method_upper in {"GET", "HEAD", "OPTIONS"} or (
        method_upper == "POST" and bool(idempotency_key)
    )
    attempts_allowed = (max_retries + 1) if can_retry else 1

    start_perf = time.perf_counter()
    attempt = 0

    while attempt < attempts_allowed:
        attempt_num = attempt + 1
        headers: Dict[str, str] = {"X-Request-ID": request_id}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        log_event(
            logger,
            logging.INFO,
            "Sending HTTP request",
            request_id=request_id,
            method=method_upper,
            url=url,
            attempt=attempt_num,
            max_attempts=attempts_allowed,
            idempotency_key=idempotency_key,
        )

        try:
            resp = client.request(
                method=method_upper,
                url=url,
                json=json_body,
                headers=headers,
                timeout=timeout,
            )
            elapsed_ms = (time.perf_counter() - start_perf) * 1000.0
            log_event(
                logger,
                logging.INFO,
                "Received HTTP response",
                request_id=request_id,
                method=method_upper,
                url=url,
                attempt=attempt_num,
                status_code=resp.status_code,
                replayed=resp.headers.get("X-Idempotency-Replayed"),
                latency_ms=round(elapsed_ms, 2),
                idempotency_key=idempotency_key,
            )
            return resp, None, elapsed_ms

        except (httpx.TimeoutException, httpx.TransportError) as exc:
            elapsed_ms = (time.perf_counter() - start_perf) * 1000.0
            err_kind = f"{type(exc).__name__}: {exc}"
            log_event(
                logger,
                logging.WARNING,
                "Request failed due to network/timeout error",
                request_id=request_id,
                method=method_upper,
                url=url,
                attempt=attempt_num,
                max_attempts=attempts_allowed,
                reason=err_kind,
                latency_ms=round(elapsed_ms, 2),
                idempotency_key=idempotency_key,
            )
            if attempt + 1 < attempts_allowed:
                backoff = min(0.25 * (2 ** attempt), 2.0)
                time.sleep(backoff)
                attempt += 1
                continue

            return None, "unknown", (time.perf_counter() - start_perf) * 1000.0

    return None, "unknown", (time.perf_counter() - start_perf) * 1000.0


def cmd_rooms(args: argparse.Namespace, logger: logging.Logger) -> int:
    request_id = str(uuid.uuid4())
    url = f"{args.base_url.rstrip('/')}/rooms"
    with httpx.Client() as client:
        resp, unknown_reason, latency_ms = send_with_policy(
            client,
            "GET",
            url,
            logger=logger,
            request_id=request_id,
            timeout=args.timeout,
            max_retries=args.max_retries,
        )

    if unknown_reason is not None or resp is None:
        print(f"[request_id={request_id}] rooms -> unknown")
        return 2

    if resp.status_code != 200:
        print(f"[request_id={request_id}] rooms -> error ({resp.status_code}): {resp.text}")
        return 1

    rooms = resp.json()
    print(f"[request_id={request_id}] rooms -> {len(rooms)} room(s) found ({latency_ms:.1f} ms)")
    for r in rooms:
        print(f"  - {r.get('id')}: capacity={r.get('capacity')} {r}")
    return 0


def cmd_show(args: argparse.Namespace, logger: logging.Logger) -> int:
    request_id = str(uuid.uuid4())
    url = f"{args.base_url.rstrip('/')}/exams/{args.exam_id}"
    with httpx.Client() as client:
        resp, unknown_reason, latency_ms = send_with_policy(
            client,
            "GET",
            url,
            logger=logger,
            request_id=request_id,
            timeout=args.timeout,
            max_retries=args.max_retries,
        )

    if unknown_reason is not None or resp is None:
        print(f"[request_id={request_id}] show {args.exam_id} -> unknown")
        return 2

    if resp.status_code == 404:
        print(f"[request_id={request_id}] show {args.exam_id} -> not found")
        return 1

    if resp.status_code != 200:
        print(f"[request_id={request_id}] show {args.exam_id} -> error ({resp.status_code}): {resp.text}")
        return 1

    booking = resp.json()
    print(
        f"[request_id={request_id}] show {args.exam_id} -> room={booking.get('room', {}).get('id')} "
        f"day={booking.get('day')} hours={booking.get('start_hour')}-{booking.get('end_hour')} ({latency_ms:.1f} ms)"
    )
    return 0


def build_schedule_payload_from_args(args: argparse.Namespace) -> Dict[str, Any]:
    return {
        "id": args.id,
        "course_code": args.course_code,
        "day": args.day,
        "start_hour": args.start_hour,
        "end_hour": args.end_hour,
        "students_count": args.students_count,
    }


def cmd_schedule(args: argparse.Namespace, logger: logging.Logger) -> int:
    request_id = str(uuid.uuid4())
    payload = build_schedule_payload_from_args(args)
    validation_errors = validate_exam_fields(payload)

    if validation_errors:
        log_event(
            logger,
            logging.WARNING,
            "Client validation failed for schedule command",
            request_id=request_id,
            exam_id=payload.get("id"),
            validation_errors=validation_errors,
        )
        print(f"[request_id={request_id}] schedule {payload.get('id')} -> rejected (validation failed):")
        for err in validation_errors:
            print(f"  - {err}")
        return 1

    idem_key = args.idempotency_key or f"single-{payload['id']}-{uuid.uuid4().hex[:12]}"
    url = f"{args.base_url.rstrip('/')}/exams"

    with httpx.Client() as client:
        resp, unknown_reason, latency_ms = send_with_policy(
            client,
            "POST",
            url,
            logger=logger,
            request_id=request_id,
            timeout=args.timeout,
            max_retries=args.max_retries,
            idempotency_key=idem_key,
            json_body=payload,
        )

    if unknown_reason is not None or resp is None:
        print(f"[request_id={request_id}] schedule {payload['id']} -> unknown")
        return 2

    try:
        body = resp.json()
    except ValueError:
        body = {"raw": resp.text}

    if resp.status_code in (200, 201):
        replayed = resp.headers.get("X-Idempotency-Replayed", "").lower() == "true"
        state_label = "replayed" if replayed else "created"
        room_id = body.get("room", {}).get("id") if isinstance(body, dict) else None
        print(
            f"[request_id={request_id}] schedule {payload['id']} -> {state_label} "
            f"(room={room_id}, latency={latency_ms:.1f} ms)"
        )
        return 0

    if resp.status_code == 422:
        problems = extract_validation_problems(body)
        print(f"[request_id={request_id}] schedule {payload['id']} -> rejected (422):")
        for p in problems:
            print(f"  - {p}")
        return 1

    print(f"[request_id={request_id}] schedule {payload['id']} -> rejected ({resp.status_code}): {body}")
    return 1


def cmd_schedule_batch(args: argparse.Namespace, logger: logging.Logger) -> int:
    if not os.path.exists(args.csv_file):
        print(f"CSV file not found: {args.csv_file}")
        return 1

    with open(args.csv_file, mode="r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    new_count = 0
    replayed_count = 0
    rejected_count = 0
    unknown_count = 0
    client_latencies_ms: List[float] = []

    url = f"{args.base_url.rstrip('/')}/exams"

    with httpx.Client() as client:
        for idx, row in enumerate(rows, start=1):
            request_id = str(uuid.uuid4())
            payload = {
                "id": str(row.get("id", "")).strip(),
                "course_code": str(row.get("course_code", "")).strip(),
                "day": str(row.get("day", "")).strip(),
                "start_hour": row.get("start_hour"),
                "end_hour": row.get("end_hour"),
                "students_count": row.get("students_count"),
            }

            validation_errors = validate_exam_fields(payload)
            if validation_errors:
                rejected_count += 1
                log_event(
                    logger,
                    logging.WARNING,
                    "Batch row rejected by client validation",
                    request_id=request_id,
                    row_index=idx,
                    exam_id=payload.get("id"),
                    outcome="rejected",
                    validation_errors=validation_errors,
                )
                print(f"[request_id={request_id}] row {idx} ({payload.get('id')}) -> rejected:")
                for err in validation_errors:
                    print(f"  - {err}")
                continue

            normalized_payload = {
                "id": payload["id"],
                "course_code": payload["course_code"],
                "day": dt.date.fromisoformat(payload["day"]).isoformat(),
                "start_hour": int(payload["start_hour"]),
                "end_hour": int(payload["end_hour"]),
                "students_count": int(payload["students_count"]),
            }
            idem_key = derive_batch_idempotency_key(normalized_payload["id"])

            resp, unknown_reason, latency_ms = send_with_policy(
                client,
                "POST",
                url,
                logger=logger,
                request_id=request_id,
                timeout=args.timeout,
                max_retries=args.max_retries,
                idempotency_key=idem_key,
                json_body=normalized_payload,
            )

            if unknown_reason is not None or resp is None:
                unknown_count += 1
                log_event(
                    logger,
                    logging.WARNING,
                    "Batch exam outcome unknown",
                    request_id=request_id,
                    row_index=idx,
                    exam_id=normalized_payload["id"],
                    outcome="unknown",
                    latency_ms=round(latency_ms, 2),
                )
                print(f"[request_id={request_id}] row {idx} ({normalized_payload['id']}) -> unknown")
                continue

            try:
                body = resp.json()
            except ValueError:
                body = {"raw": resp.text}

            if resp.status_code in (200, 201):
                client_latencies_ms.append(latency_ms)
                replayed = resp.headers.get("X-Idempotency-Replayed", "").lower() == "true"
                if replayed:
                    replayed_count += 1
                    outcome = "replayed"
                else:
                    new_count += 1
                    outcome = "new"

                room_id = body.get("room", {}).get("id") if isinstance(body, dict) else None
                log_event(
                    logger,
                    logging.INFO,
                    "Batch exam scheduled",
                    request_id=request_id,
                    row_index=idx,
                    exam_id=normalized_payload["id"],
                    room_id=room_id,
                    outcome=outcome,
                    latency_ms=round(latency_ms, 2),
                )
                print(
                    f"[request_id={request_id}] row {idx} ({normalized_payload['id']}) -> {outcome} "
                    f"(room={room_id}, latency={latency_ms:.1f} ms)"
                )
            else:
                rejected_count += 1
                problems = extract_validation_problems(body)
                log_event(
                    logger,
                    logging.WARNING,
                    "Batch exam rejected by server",
                    request_id=request_id,
                    row_index=idx,
                    exam_id=normalized_payload["id"],
                    outcome="rejected",
                    status_code=resp.status_code,
                    problems=problems,
                )
                print(f"[request_id={request_id}] row {idx} ({normalized_payload['id']}) -> rejected ({resp.status_code}):")
                for p in problems:
                    print(f"  - {p}")

    p50 = percentile(client_latencies_ms, 50)
    p95 = percentile(client_latencies_ms, 95)

    print("\n--- Batch Summary ---")
    print(f"Total rows: {len(rows)}")
    print(f"New: {new_count} | Replayed: {replayed_count} | Rejected: {rejected_count} | Unknown: {unknown_count}")
    print(f"Client latency (ms) -> p50: {p50}, p95: {p95}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Safe CLI Client for the Exams Office")
    parser.add_argument("--base-url", default=DEFAULT_SCHEDULER_URL, help="Exam Scheduler base URL")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="Request timeout in seconds")
    parser.add_argument("--max-retries", type=int, default=DEFAULT_MAX_RETRIES, help="Max retry attempts")
    parser.add_argument("--log-file", default=DEFAULT_LOG_FILE, help="Path to JSON log file")

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("rooms", help="List available rooms")

    show_p = subparsers.add_parser("show", help="Show booking details for an exam ID")
    show_p.add_argument("exam_id", help="Exam ID (e.g., E101)")

    sched_p = subparsers.add_parser("schedule", help="Schedule a single exam")
    sched_p.add_argument("--id", required=True, help="Exam ID (e.g., E101)")
    sched_p.add_argument("--course-code", required=True, help="Course code (e.g., CS301)")
    sched_p.add_argument("--day", required=True, help="Exam date YYYY-MM-DD")
    sched_p.add_argument("--start-hour", type=int, required=True, help="Start hour (8..20)")
    sched_p.add_argument("--end-hour", type=int, required=True, help="End hour (8..20)")
    sched_p.add_argument("--students-count", type=int, required=True, help="Number of students (1..500)")
    sched_p.add_argument("--idempotency-key", default=None, help="Optional explicit Idempotency-Key")

    batch_p = subparsers.add_parser("schedule-batch", help="Schedule exams from a CSV file")
    batch_p.add_argument("csv_file", help="Path to CSV file")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logger = configure_json_logger(args.log_file)

    if args.command == "rooms":
        return cmd_rooms(args, logger)
    if args.command == "show":
        return cmd_show(args, logger)
    if args.command == "schedule":
        return cmd_schedule(args, logger)
    if args.command == "schedule-batch":
        return cmd_schedule_batch(args, logger)

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())