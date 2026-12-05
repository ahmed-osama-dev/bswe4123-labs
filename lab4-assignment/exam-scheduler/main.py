
import asyncio
import logging
from datetime import date
from typing import Any, Dict, List, Optional

import httpx
from fastapi import FastAPI, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator

from config import load_config
from observability import (
    format_error_response,
    get_json_logger,
    get_request_id,
    install_observability,
    log_json_event,
)

logger = get_json_logger("exam-scheduler", logging.INFO)
config = load_config()

app = FastAPI(title="Exam Scheduler Service")
install_observability(app, logger, service_name="exam-scheduler")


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
                    reason=f"HTTP_{response.status_code}",
                )
                return response

            if response.status_code >= 500:
                reason = f"HTTP_{response.status_code}"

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

        # Connection errors must be handled before general timeouts.
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            reason = f"{type(exc).__name__}: {exc}"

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
            reason = f"{type(exc).__name__}: {exc}"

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


@app.get("/config")
def get_config():
    return {
        "room_booking_url": config.room_booking_url,
        "request_timeout": config.request_timeout,
        "max_retries": config.max_retries,
    }


@app.post(
    "/exams",
    status_code=status.HTTP_201_CREATED,
    response_model=ExamScheduleResponse,
)
async def schedule_exam(exam: ExamRequest, request: Request):
    request_id = getattr(request.state, "request_id", None) or get_request_id()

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
                f"Room Booking Service returned {rooms_resp.status_code} after retries while fetching rooms",
            )

        if rooms_resp.status_code != 200:
            _raise_error(
                request_id,
                status.HTTP_502_BAD_GATEWAY,
                "BAD_GATEWAY",
                f"Unexpected response fetching rooms: {rooms_resp.status_code}",
            )

        rooms_data: List[Dict[str, Any]] = rooms_resp.json()

        candidate_rooms = sorted(
            [r for r in rooms_data if r["capacity"] >= exam.students_count],
            key=lambda r: r["capacity"],
        )

        booking_id = f"exam-{exam.id}"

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
                    f"Room Booking Service returned {bookings_resp.status_code} after retries while checking availability",
                )

            if bookings_resp.status_code == 404:
                continue

            if bookings_resp.status_code != 200:
                _raise_error(
                    request_id,
                    status.HTTP_502_BAD_GATEWAY,
                    "BAD_GATEWAY",
                    f"Unexpected response checking bookings: {bookings_resp.status_code}",
                )

            if not is_time_free(
                bookings_resp.json(),
                exam.start_hour,
                exam.end_hour,
            ):
                continue

            payload = {
                "room_id": room["id"],
                "date": exam.day.isoformat(),
                "start_hour": exam.start_hour,
                "end_hour": exam.end_hour,
                "purpose": f"Exam {exam.course_code} ({exam.id})",
            }

            try:
                book_resp = await request_with_retry(
                    client,
                    "PUT",
                    f"/bookings/{booking_id}",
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
                )

                return ExamScheduleResponse(
                    exam_id=exam.id,
                    course_code=exam.course_code,
                    day=exam.day,
                    start_hour=exam.start_hour,
                    end_hour=exam.end_hour,
                    students_count=exam.students_count,
                    room=room,
                    booking=book_resp.json(),
                )

            if book_resp.status_code == 409:
                continue

            if book_resp.status_code >= 500:
                _raise_error(
                    request_id,
                    status.HTTP_502_BAD_GATEWAY,
                    "BAD_GATEWAY",
                    f"Room Booking Service returned {book_resp.status_code} after retries during booking",
                )

            _raise_error(
                request_id,
                status.HTTP_502_BAD_GATEWAY,
                "BAD_GATEWAY",
                f"Unexpected booking response: {book_resp.status_code}",
            )

        _raise_error(
            request_id,
            status.HTTP_409_CONFLICT,
            "CONFLICT",
            "No free room with sufficient capacity available for the requested time",
        )
