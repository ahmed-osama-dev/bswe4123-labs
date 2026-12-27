import datetime as dt
import json
import logging
import time
import uuid
from contextvars import ContextVar
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


request_id_context = ContextVar("request_id", default=None)


def get_request_id() -> str:
    return request_id_context.get() or str(uuid.uuid4())


def get_json_logger(
    name: str,
    level: int = logging.INFO,
    log_file: Optional[str] = None,
) -> logging.Logger:
    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.handlers.clear()

    formatter = logging.Formatter("%(message)s")

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    if log_file:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    logger.propagate = False
    return logger


def log_json_event(
    logger: logging.Logger,
    level: int,
    message: str,
    request_id: Optional[str] = None,
    service: Optional[str] = None,
    **extra: Any,
) -> None:
    event: Dict[str, Any] = {
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        "level": logging.getLevelName(level),
        "message": message,
        "request_id": request_id or get_request_id(),
    }
    if service:
        event["service"] = service
    event.update(extra)

    logger.log(level, json.dumps(event, default=str, ensure_ascii=False))


def format_error_response(
    status_code: int,
    code: str,
    message: str,
    request_id: str,
    errors: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    response: Dict[str, Any] = {
        "status_code": status_code,
        "code": code,
        "message": message,
        "request_id": request_id,
    }
    if errors is not None:
        response["errors"] = errors
    return response


def install_observability(
    app: FastAPI,
    logger: logging.Logger,
    service_name: str,
) -> None:
    @app.middleware("http")
    async def observability_middleware(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = request_id_context.set(request_id)
        request.state.request_id = request_id
        start_perf = time.perf_counter()

        try:
            response = await call_next(request)
            duration_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)
            response.headers["X-Request-ID"] = request_id

            log_json_event(
                logger,
                logging.INFO,
                "Request completed",
                request_id=request_id,
                service=service_name,
                method=request.method,
                path=request.url.path,
                status_code=response.status_code,
                duration_ms=duration_ms,
            )

            return response

        except Exception as exc:
            duration_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)
            log_json_event(
                logger,
                logging.ERROR,
                "Unhandled request error",
                request_id=request_id,
                service=service_name,
                method=request.method,
                path=request.url.path,
                duration_ms=duration_ms,
                reason=str(exc),
            )
            return JSONResponse(
                status_code=500,
                content=format_error_response(
                    status_code=500,
                    code="INTERNAL_SERVER_ERROR",
                    message="An unexpected error occurred",
                    request_id=request_id,
                ),
                headers={"X-Request-ID": request_id},
            )

        finally:
            request_id_context.reset(token)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        request_id = getattr(request.state, "request_id", None) or get_request_id()
        errors: List[Dict[str, Any]] = []
        messages: List[str] = []

        for err in exc.errors():
            loc = [str(part) for part in err.get("loc", ()) if part != "body"]
            field = ".".join(loc) if loc else "request"
            msg = err.get("msg", "Invalid value")
            errors.append({"field": field, "message": msg})
            messages.append(f"{field}: {msg}")

        combined_message = "; ".join(messages)

        log_json_event(
            logger,
            logging.WARNING,
            "Validation error",
            request_id=request_id,
            service=service_name,
            method=request.method,
            path=request.url.path,
            status_code=422,
            errors=errors,
        )

        return JSONResponse(
            status_code=422,
            content=format_error_response(
                status_code=422,
                code="VALIDATION_ERROR",
                message=combined_message,
                request_id=request_id,
                errors=errors,
            ),
            headers={"X-Request-ID": request_id},
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        request_id = getattr(request.state, "request_id", None) or get_request_id()

        if isinstance(exc.detail, dict):
            body = dict(exc.detail)
            body["status_code"] = exc.status_code
            body["request_id"] = request_id
            message = str(body.get("message", exc.detail))
            code = str(body.get("code", f"HTTP_{exc.status_code}"))
        else:
            message = str(exc.detail)
            code = f"HTTP_{exc.status_code}"
            body = format_error_response(
                status_code=exc.status_code,
                code=code,
                message=message,
                request_id=request_id,
            )

        log_json_event(
            logger,
            logging.WARNING if exc.status_code < 500 else logging.ERROR,
            "HTTP error",
            request_id=request_id,
            service=service_name,
            method=request.method,
            path=request.url.path,
            status_code=exc.status_code,
            code=code,
            reason=message,
        )

        return JSONResponse(
            status_code=exc.status_code,
            content=body,
            headers={"X-Request-ID": request_id},
        )

    @app.exception_handler(StarletteHTTPException)
    async def starlette_http_exception_handler(request: Request, exc: StarletteHTTPException):
        request_id = getattr(request.state, "request_id", None) or get_request_id()
        message = str(exc.detail)
        code = f"HTTP_{exc.status_code}"

        log_json_event(
            logger,
            logging.WARNING if exc.status_code < 500 else logging.ERROR,
            "HTTP error",
            request_id=request_id,
            service=service_name,
            method=request.method,
            path=request.url.path,
            status_code=exc.status_code,
            code=code,
            reason=message,
        )

        return JSONResponse(
            status_code=exc.status_code,
            content=format_error_response(
                status_code=exc.status_code,
                code=code,
                message=message,
                request_id=request_id,
            ),
            headers={"X-Request-ID": request_id},
        )