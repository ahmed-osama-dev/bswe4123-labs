
import asyncio
import logging
import os
import random
from datetime import date
from typing import Dict, List

from fastapi import FastAPI, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, field_validator, ValidationInfo

from observability import (
    format_error_response,
    get_json_logger,
    get_request_id,
    install_observability,
    log_json_event,
)


BOOKING_DELAY = float(os.getenv("BOOKING_DELAY", "0.0"))
FAILURE_RATE = float(os.getenv("FAILURE_RATE", "0.3"))


logger = get_json_logger("room-booking", logging.INFO)

app = FastAPI(title="Campus Room Booking Service")

install_observability(
    app,
    logger,
    service_name="room-booking"
)


class Room(BaseModel):
    id: str = Field(..., min_length=1)
    building: str = Field(..., min_length=1)
    capacity: int = Field(..., gt=0)


class BookingCreate(BaseModel):
    room_id: str = Field(..., min_length=1)
    date: date
    start_hour: int = Field(..., ge=8, le=20)
    end_hour: int = Field(..., ge=8, le=20)
    purpose: str = Field(..., min_length=1)

    @field_validator("date")
    @classmethod
    def validate_date(cls, value: date) -> date:
        if value < date.today():
            raise ValueError("Booking date cannot be in the past")
        return value

    @field_validator("end_hour")
    @classmethod
    def validate_end_hour(
        cls,
        value: int,
        info: ValidationInfo
    ) -> int:

        start_hour = info.data.get("start_hour")

        if start_hour is not None and value <= start_hour:
            raise ValueError(
                "end_hour must be greater than start_hour"
            )

        return value


class Booking(BookingCreate):
    booking_id: str


rooms: Dict[str, Room] = {}
bookings: Dict[str, Booking] = {}

@app.on_event("startup")
async def seed_demo_rooms():
    # Synthetic training data only; explicit environment switch.
    if os.getenv("DEMO_SEED_ROOMS", "0") == "1":
        for room in (Room(id="LAB-A", building="Demo", capacity=100),
                     Room(id="LAB-B", building="Demo", capacity=150)):
            rooms.setdefault(room.id, room)

@app.get("/health/live")
async def live():
    return {"status": "live", "service": "room-booking"}

@app.get("/health/ready")
async def ready():
    # No remote dependency, bypass the deliberate business-endpoint failure injection.
    return {"status": "ready", "service": "room-booking"}


def is_overlapping(
    b1: BookingCreate,
    b2: BookingCreate
) -> bool:

    if b1.room_id != b2.room_id or b1.date != b2.date:
        return False

    return (
        b1.start_hour < b2.end_hour
        and b2.start_hour < b1.end_hour
    )


async def apply_delay() -> None:
    if BOOKING_DELAY > 0:
        await asyncio.sleep(BOOKING_DELAY)


def maybe_inject_failure(
    request: Request,
    operation: str
) -> None:

    req_id = (
        getattr(request.state, "request_id", None)
        or get_request_id()
    )

    if FAILURE_RATE > 0.0 and random.random() < FAILURE_RATE:

        log_json_event(
            logger,
            logging.WARNING,
            "Injected simulated failure in room-booking service",
            request_id=req_id,
            service="room-booking",
            operation=operation,
            failure_rate=FAILURE_RATE,
            status_code=503,
            reason="simulated_failure_rate",
        )

        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=format_error_response(
                status_code=503,
                code="SERVICE_UNAVAILABLE",
                message=f"Simulated failure during {operation}",
                request_id=req_id,
            ),
        )


@app.post(
    "/rooms",
    status_code=status.HTTP_201_CREATED,
    response_model=Room
)
async def add_room(
    room: Room,
    request: Request
):

    await apply_delay()
    maybe_inject_failure(request, "add_room")

    req_id = (
        getattr(request.state, "request_id", None)
        or get_request_id()
    )

    if room.id in rooms:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=format_error_response(
                status_code=409,
                code="CONFLICT",
                message="Room already exists",
                request_id=req_id,
            ),
        )

    rooms[room.id] = room
    return room


@app.get(
    "/rooms",
    response_model=List[Room]
)
async def get_rooms(request: Request):

    await apply_delay()
    maybe_inject_failure(request, "get_rooms")

    return list(rooms.values())


@app.get(
    "/rooms/{room_id}",
    response_model=Room
)
async def get_room(
    room_id: str,
    request: Request
):

    await apply_delay()
    maybe_inject_failure(request, "get_room")

    req_id = (
        getattr(request.state, "request_id", None)
        or get_request_id()
    )

    if room_id not in rooms:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=format_error_response(
                status_code=404,
                code="NOT_FOUND",
                message="Room not found",
                request_id=req_id,
            ),
        )

    return rooms[room_id]


@app.put(
    "/bookings/{booking_id}",
    response_model=Booking
)
async def book_room(
    booking_id: str,
    payload: BookingCreate,
    response: Response,
    request: Request
):

    await apply_delay()
    maybe_inject_failure(request, "book_room")

    req_id = (
        getattr(request.state, "request_id", None)
        or get_request_id()
    )

    if payload.room_id not in rooms:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=format_error_response(
                status_code=404,
                code="NOT_FOUND",
                message="Room not found",
                request_id=req_id,
            ),
        )

    if booking_id in bookings:

        existing = bookings[booking_id]

        if existing == Booking(
            booking_id=booking_id,
            **payload.model_dump()
        ):
            return existing

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=format_error_response(
                status_code=409,
                code="CONFLICT",
                message="Booking ID already used with different details",
                request_id=req_id,
            ),
        )

    for existing in bookings.values():

        if is_overlapping(payload, existing):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=format_error_response(
                    status_code=409,
                    code="CONFLICT",
                    message="Booking overlaps with an existing booking",
                    request_id=req_id,
                ),
            )

    new_booking = Booking(
        booking_id=booking_id,
        **payload.model_dump()
    )

    bookings[booking_id] = new_booking

    response.status_code = status.HTTP_201_CREATED

    return new_booking


@app.get(
    "/bookings",
    response_model=List[Booking]
)
async def get_bookings_by_date(
    request: Request,
    room_id: str = Query(..., min_length=1),
    date: date = Query(...),
):

    await apply_delay()
    maybe_inject_failure(request, "get_bookings_by_date")

    req_id = (
        getattr(request.state, "request_id", None)
        or get_request_id()
    )

    if room_id not in rooms:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=format_error_response(
                status_code=404,
                code="NOT_FOUND",
                message="Room not found",
                request_id=req_id,
            ),
        )

    return [
        booking
        for booking in bookings.values()
        if booking.room_id == room_id
        and booking.date == date
    ]


@app.get(
    "/bookings/{booking_id}",
    response_model=Booking
)
async def get_booking(
    booking_id: str,
    request: Request
):

    await apply_delay()
    maybe_inject_failure(request, "get_booking")

    req_id = (
        getattr(request.state, "request_id", None)
        or get_request_id()
    )

    if booking_id not in bookings:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=format_error_response(
                status_code=404,
                code="NOT_FOUND",
                message="Booking not found",
                request_id=req_id,
            ),
        )

    return bookings[booking_id]


@app.delete("/bookings/{booking_id}")
async def delete_booking(
    booking_id: str,
    request: Request
):

    await apply_delay()
    maybe_inject_failure(request, "delete_booking")

    req_id = (
        getattr(request.state, "request_id", None)
        or get_request_id()
    )

    if booking_id not in bookings:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=format_error_response(
                status_code=404,
                code="NOT_FOUND",
                message="Booking not found",
                request_id=req_id,
            ),
        )

    deleted = bookings.pop(booking_id)

    return {"deleted": deleted}
