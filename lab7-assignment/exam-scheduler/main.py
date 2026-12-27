import asyncio
import hashlib
import json
import logging
import os
from datetime import date
from typing import Any, Dict, List, Optional, Set, Tuple

import httpx
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from config import load_config
from messaging import BackgroundPublisher, event_from_schedule
from observability import (
    format_error_response,
    get_json_logger,
    get_request_id,
    install_observability,
    log_json_event,
)

logger = get_json_logger("exam-scheduler", logging.INFO)
config = load_config()
event_publisher = BackgroundPublisher()

app = FastAPI(title="Exam Scheduler Service")
install_observability(app, logger, service_name="exam-scheduler")

@app.on_event("shutdown")
async def drain_event_publisher():
    await event_publisher.drain()

# Completed responses keyed by Idempotency-Key:
# key -> (body_hash, status_code, payload_dict)
_idempotency_store: Dict[str, Tuple[str, int, Dict[str, Any]]] = {}

# Active in-flight futures keyed by Idempotency-Key so concurrent identical requests
# await the same execution instead of racing on room booking.
_in_flight_futures: Dict[str, asyncio.Future] = {}

_idempotency_lock = asyncio.Lock()
_dropped_first_reply_keys: Set[str] = set()
_scheduled_exams: Dict[str, Dict[str, Any]] = {}


def _should_drop_first_reply() -> bool:
    return os.getenv("DROP_FIRST_REPLY", "").strip().lower() in {"1", "true", "yes"}


def _compute_body_hash(exam: "ExamRequest") -> str:
    canonical = json.dumps(
        exam.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _safe_json(response: httpx.Response) -> Optional[Any]:
    try:
        return response.json()
    except (ValueError, json.JSONDecodeError):
        return None


class ExamRequest(BaseModel):
    id: str = Field(
        ...,
        pattern=r"^E\d{3,}$",
        description="Exam ID must start with E followed by at least 3 digits",
    )

    course_code: str = Field(
        ...,
        pattern=r"^[A-Z]{2,4}\d{3}$",
        description="Course code must contain 2-4 uppercase letters followed by 3 digits",
    )

    day: date

    start_hour: int = Field(..., ge=8, le=20)

    end_hour: int = Field(..., ge=8, le=20)

    students_count: int = Field(..., ge=1, le=500)

    @field_validator("day")
    @classmethod
    def validate_day(cls, value: date) -> date:
        if value < date.today():
            raise ValueError("Exam day cannot be in the past")
        return value

    @field_validator("end_hour")
    @classmethod
    def validate_hours(cls, value: int, info) -> int:
        start_hour = info.data.get("start_hour")
        if start_hour is not None and value <= start_hour:
            raise ValueError("end_hour must be greater than start_hour")
        return value


class ExamScheduleResponse(BaseModel):
    exam_id: str
    course_code: str
    day: date
    start_hour: int
    end_hour: int
    students_count: int
    room: Dict[str, Any]
    booking: Dict[str, Any]


def is_time_free(
    bookings_list: List[Dict[str, Any]],
    start_hour: int,
    end_hour: int,
) -> bool:
    for b in bookings_list:
        if start_hour < b["end_hour"] and b["start_hour"] < end_hour:
            return False
    return True


def _raise_error(
    request_id: str,
    status_code: int,
    code: str,
    message: str,
) -> None:
    raise HTTPException(
        status_code=status_code,
        detail=format_error_response(
            status_code=status_code,
            code=code,
            message=message,
            request_id=request_id,
        ),
    )


async def request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    *,
    request_id: str,
    params: Optional[Dict[str, Any]] = None,
    json_body: Optional[Dict[str, Any]] = None,
) -> httpx.Response:
    url = f"{config.room_booking_url}{path}"
    max_attempts = config.max_retries + 1
    attempt = 0
    headers = {"X-Request-ID": request_id}

    while True:
        attempt_num = attempt + 1

        try:
            log_json_event(
                logger,
                logging.INFO,
                "Sending request to room-booking",
                request_id=request_id,
                service="exam-scheduler",
                method=method,
                url=url,
                attempt=attempt_num,
                max_attempts=max_attempts,
            )

            response = await client.request(
                method=method,
                url=url,
                params=params,
                json=json_body,
                headers=headers,
                timeout=config.request_timeout,
            )

            if 400 <= response.status_code < 500:
                log_json_event(
                    logger,
                    logging.WARNING,
                    "Non-retriable 4xx response from room-booking",
                    request_id=request_id,
                    service="exam-scheduler",
                    method=method,
                    url=url,
                    attempt=attempt_num,
                    status_code=response.status_code,
                    reason="HTTP_{0}".format(response.status_code),
                )
                return response

            if response.status_code >= 500:
                reason = "HTTP_{0}".format(response.status_code)

                if attempt >= config.max_retries:
                    log_json_event(
                        logger,
                        logging.ERROR,
                        "Exhausted retries on 5xx response",
                        request_id=request_id,
                        service="exam-scheduler",
                        method=method,
                        url=url,
                        attempt=attempt_num,
                        max_attempts=max_attempts,
                        status_code=response.status_code,
                        reason=reason,
                    )
                    return response

                backoff = 0.5 * (2 ** attempt)

                log_json_event(
                    logger,
                    logging.WARNING,
                    "Retrying after 5xx response",
                    request_id=request_id,
                    service="exam-scheduler",
                    method=method,
                    url=url,
                    attempt=attempt_num,
                    next_attempt=attempt_num + 1,
                    max_attempts=max_attempts,
                    status_code=response.status_code,
                    backoff=backoff,
                    reason=reason,
                )

                await asyncio.sleep(backoff)
                attempt += 1
                continue

            return response

        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            reason = "{0}: {1}".format(type(exc).__name__, exc)

            if attempt >= config.max_retries:
                log_json_event(
                    logger,
                    logging.ERROR,
                    "Exhausted retries on connection error",
                    request_id=request_id,
                    service="exam-scheduler",
                    method=method,
                    url=url,
                    attempt=attempt_num,
                    max_attempts=max_attempts,
                    reason=reason,
                )
                raise

            backoff = 0.5 * (2 ** attempt)

            log_json_event(
                logger,
                logging.WARNING,
                "Retrying after connection error",
                request_id=request_id,
                service="exam-scheduler",
                method=method,
                url=url,
                attempt=attempt_num,
                next_attempt=attempt_num + 1,
                max_attempts=max_attempts,
                backoff=backoff,
                reason=reason,
            )

            await asyncio.sleep(backoff)
            attempt += 1

        except httpx.TimeoutException as exc:
            reason = "{0}: {1}".format(type(exc).__name__, exc)

            if attempt >= config.max_retries:
                log_json_event(
                    logger,
                    logging.ERROR,
                    "Exhausted retries on timeout",
                    request_id=request_id,
                    service="exam-scheduler",
                    method=method,
                    url=url,
                    attempt=attempt_num,
                    max_attempts=max_attempts,
                    reason=reason,
                )
                raise

            backoff = 0.5 * (2 ** attempt)

            log_json_event(
                logger,
                logging.WARNING,
                "Retrying after timeout",
                request_id=request_id,
                service="exam-scheduler",
                method=method,
                url=url,
                attempt=attempt_num,
                next_attempt=attempt_num + 1,
                max_attempts=max_attempts,
                backoff=backoff,
                reason=reason,
            )

            await asyncio.sleep(backoff)
            attempt += 1


async def _execute_schedule_exam(
    exam: ExamRequest,
    request_id: str,
    idempotency_key: str,
    body_hash: str,
) -> Tuple[int, Dict[str, Any], bool]:
    async with httpx.AsyncClient() as client:
        try:
            rooms_resp = await request_with_retry(
                client,
                "GET",
                "/rooms",
                request_id=request_id,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout):
            _raise_error(
                request_id,
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "SERVICE_UNAVAILABLE",
                "Room Booking Service unreachable while fetching rooms",
            )
        except httpx.TimeoutException:
            _raise_error(
                request_id,
                status.HTTP_504_GATEWAY_TIMEOUT,
                "GATEWAY_TIMEOUT",
                "Room Booking Service timed out while fetching rooms",
            )

        if rooms_resp.status_code >= 500:
            _raise_error(
                request_id,
                status.HTTP_502_BAD_GATEWAY,
                "BAD_GATEWAY",
                "Room Booking Service returned {0} after retries while fetching rooms".format(
                    rooms_resp.status_code
                ),
            )

        if rooms_resp.status_code != 200:
            _raise_error(
                request_id,
                status.HTTP_502_BAD_GATEWAY,
                "BAD_GATEWAY",
                "Unexpected response fetching rooms: {0}".format(rooms_resp.status_code),
            )

        rooms_data = _safe_json(rooms_resp)
        if not isinstance(rooms_data, list):
            _raise_error(
                request_id,
                status.HTTP_502_BAD_GATEWAY,
                "BAD_GATEWAY",
                "Invalid JSON response while fetching rooms",
            )

        candidate_rooms = sorted(
            [
                r
                for r in rooms_data
                if isinstance(r, dict) and r.get("capacity", 0) >= exam.students_count
            ],
            key=lambda r: r["capacity"],
        )

        booking_id = "exam-{0}".format(exam.id)

        for room in candidate_rooms:
            try:
                bookings_resp = await request_with_retry(
                    client,
                    "GET",
                    "/bookings",
                    request_id=request_id,
                    params={
                        "room_id": room["id"],
                        "date": exam.day.isoformat(),
                    },
                )
            except (httpx.ConnectError, httpx.ConnectTimeout):
                _raise_error(
                    request_id,
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    "SERVICE_UNAVAILABLE",
                    "Room Booking Service unreachable while checking availability",
                )
            except httpx.TimeoutException:
                _raise_error(
                    request_id,
                    status.HTTP_504_GATEWAY_TIMEOUT,
                    "GATEWAY_TIMEOUT",
                    "Room Booking Service timed out while checking availability",
                )

            if bookings_resp.status_code >= 500:
                _raise_error(
                    request_id,
                    status.HTTP_502_BAD_GATEWAY,
                    "BAD_GATEWAY",
                    "Room Booking Service returned {0} after retries while checking availability".format(
                        bookings_resp.status_code
                    ),
                )

            if bookings_resp.status_code == 404:
                continue

            if bookings_resp.status_code != 200:
                _raise_error(
                    request_id,
                    status.HTTP_502_BAD_GATEWAY,
                    "BAD_GATEWAY",
                    "Unexpected response checking bookings: {0}".format(
                        bookings_resp.status_code
                    ),
                )

            bookings_data = _safe_json(bookings_resp)
            if not isinstance(bookings_data, list):
                _raise_error(
                    request_id,
                    status.HTTP_502_BAD_GATEWAY,
                    "BAD_GATEWAY",
                    "Invalid JSON response while checking bookings",
                )

            if not is_time_free(
                bookings_data,
                exam.start_hour,
                exam.end_hour,
            ):
                continue

            payload = {
                "room_id": room["id"],
                "date": exam.day.isoformat(),
                "start_hour": exam.start_hour,
                "end_hour": exam.end_hour,
                "purpose": "Exam {0} ({1})".format(exam.course_code, exam.id),
            }

            try:
                book_resp = await request_with_retry(
                    client,
                    "PUT",
                    "/bookings/{0}".format(booking_id),
                    request_id=request_id,
                    json_body=payload,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout):
                _raise_error(
                    request_id,
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    "SERVICE_UNAVAILABLE",
                    "Room Booking Service unreachable while booking room",
                )
            except httpx.TimeoutException:
                _raise_error(
                    request_id,
                    status.HTTP_504_GATEWAY_TIMEOUT,
                    "GATEWAY_TIMEOUT",
                    "Room Booking Service timed out while booking room",
                )

            if book_resp.status_code in (200, 201):
                booking_json = _safe_json(book_resp)
                if not isinstance(booking_json, dict):
                    _raise_error(
                        request_id,
                        status.HTTP_502_BAD_GATEWAY,
                        "BAD_GATEWAY",
                        "Invalid JSON response while confirming room booking",
                    )

                result_model = ExamScheduleResponse(
                    exam_id=exam.id,
                    course_code=exam.course_code,
                    day=exam.day,
                    start_hour=exam.start_hour,
                    end_hour=exam.end_hour,
                    students_count=exam.students_count,
                    room=room,
                    booking=booking_json,
                )
                result_payload = result_model.model_dump(mode="json")

                drop_now = False
                async with _idempotency_lock:
                    _scheduled_exams[exam.id] = result_payload
                    _idempotency_store[idempotency_key] = (
                        body_hash,
                        status.HTTP_201_CREATED,
                        result_payload,
                    )
                    if (
                        _should_drop_first_reply()
                        and idempotency_key not in _dropped_first_reply_keys
                    ):
                        _dropped_first_reply_keys.add(idempotency_key)
                        drop_now = True

                # Queue publication only on the booking-success path, never on cached retries.
                try:
                    event_publisher.enqueue(event_from_schedule(result_payload))
                except Exception as exc:
                    log_json_event(logger, logging.ERROR, "Event enqueue failed; exam remains scheduled",
                                   request_id=request_id, exam_id=exam.id,
                                   reason=type(exc).__name__)

                if drop_now:
                    log_json_event(
                        logger,
                        logging.WARNING,
                        "Dropping first reply after booking succeeded",
                        request_id=request_id,
                        service="exam-scheduler",
                        idempotency_key=idempotency_key,
                        exam_id=exam.id,
                        booking_id=booking_id,
                    )
                    await asyncio.sleep(config.request_timeout + 0.5)

                log_json_event(
                    logger,
                    logging.INFO,
                    "Exam scheduled successfully",
                    request_id=request_id,
                    service="exam-scheduler",
                    exam_id=exam.id,
                    course_code=exam.course_code,
                    room_id=room["id"],
                    booking_id=booking_id,
                    idempotency_key=idempotency_key,
                )

                return status.HTTP_201_CREATED, result_payload, False

            if book_resp.status_code == 409:
                continue

            if book_resp.status_code >= 500:
                _raise_error(
                    request_id,
                    status.HTTP_502_BAD_GATEWAY,
                    "BAD_GATEWAY",
                    "Room Booking Service returned {0} after retries during booking".format(
                        book_resp.status_code
                    ),
                )

            _raise_error(
                request_id,
                status.HTTP_502_BAD_GATEWAY,
                "BAD_GATEWAY",
                "Unexpected booking response: {0}".format(book_resp.status_code),
            )

        _raise_error(
            request_id,
            status.HTTP_409_CONFLICT,
            "CONFLICT",
            "No free room with sufficient capacity available for the requested time",
        )


@app.get("/health/live")
async def live():
    return {"status": "live", "service": "exam-scheduler"}

@app.get("/health/ready")
async def ready():
    # Booking is a hard dependency. Broker health is reported by its own
    # container; publication is deliberately best-effort in Lab 6.
    try:
        async with httpx.AsyncClient(timeout=1.0) as client:
            response = await client.get(f"{config.room_booking_url}/health/ready")
        if response.status_code == 200:
            return {"status": "ready", "room_booking": "ready"}
    except httpx.HTTPError:
        pass
    return JSONResponse(status_code=503, content={
        "status": "not_ready", "room_booking": "unavailable"})


@app.get("/config")
def get_config():
    return {
        "room_booking_url": config.room_booking_url,
        "request_timeout": config.request_timeout,
        "max_retries": config.max_retries,
    }


@app.get("/exams/{exam_id}")
async def get_exam_booking(exam_id: str, request: Request):
    request_id = getattr(request.state, "request_id", None) or get_request_id()
    async with _idempotency_lock:
        record = _scheduled_exams.get(exam_id)
    if not record:
        _raise_error(
            request_id,
            status.HTTP_404_NOT_FOUND,
            "NOT_FOUND",
            "No booking found for exam {0}".format(exam_id),
        )
    return record


@app.post(
    "/exams",
    status_code=status.HTTP_201_CREATED,
    response_model=ExamScheduleResponse,
)
async def schedule_exam(exam: ExamRequest, request: Request):
    request_id = getattr(request.state, "request_id", None) or get_request_id()
    raw_key = request.headers.get("Idempotency-Key")
    idempotency_key = raw_key.strip() if raw_key else ""

    if not idempotency_key:
        _raise_error(
            request_id,
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "IDEMPOTENCY_KEY_REQUIRED",
            "Idempotency-Key header is required for POST /exams",
        )

    body_hash = _compute_body_hash(exam)

    while True:
        leader_future: Optional[asyncio.Future] = None
        is_leader = False

        async with _idempotency_lock:
            cached = _idempotency_store.get(idempotency_key)
            if cached is not None:
                stored_hash, stored_status, stored_payload = cached
                if stored_hash != body_hash:
                    _raise_error(
                        request_id,
                        status.HTTP_422_UNPROCESSABLE_ENTITY,
                        "IDEMPOTENCY_KEY_CONFLICT",
                        "Idempotency-Key reused with a different request payload",
                    )
                return JSONResponse(
                    status_code=stored_status,
                    content=stored_payload,
                    headers={"X-Idempotency-Replayed": "true"},
                )

            existing_future = _in_flight_futures.get(idempotency_key)
            if existing_future is not None:
                leader_future = existing_future
            else:
                loop = asyncio.get_running_loop()
                leader_future = loop.create_future()
                _in_flight_futures[idempotency_key] = leader_future
                is_leader = True

        if not is_leader and leader_future is not None:
            try:
                await asyncio.shield(leader_future)
            except Exception:
                pass
            continue

        try:
            resp_status, payload_dict, _ = await _execute_schedule_exam(
                exam=exam,
                request_id=request_id,
                idempotency_key=idempotency_key,
                body_hash=body_hash,
            )
            async with _idempotency_lock:
                _idempotency_store[idempotency_key] = (body_hash, resp_status, payload_dict)
                fut = _in_flight_futures.pop(idempotency_key, None)
                if fut is not None and not fut.done():
                    fut.set_result((resp_status, payload_dict))

            return JSONResponse(
                status_code=resp_status,
                content=payload_dict,
                headers={"X-Idempotency-Replayed": "false"},
            )
        except Exception as exc:
            async with _idempotency_lock:
                fut = _in_flight_futures.pop(idempotency_key, None)
                if fut is not None and not fut.done():
                    fut.set_exception(exc)
                    fut.exception()  # mark as retrieved when no follower is waiting
            raise