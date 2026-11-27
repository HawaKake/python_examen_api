"""Logs JSON structurés (structlog), request_id propagé, masquage des numéros (XG-03), métriques."""

import logging
import re
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any
from urllib.parse import unquote

import structlog
from fastapi import FastAPI, Request, Response
from prometheus_client import CollectorRegistry, Counter, Histogram
from starlette.responses import JSONResponse

from app.config import settings

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
PHONE_RE = re.compile(r"\+221\s?(7\d)\d{5}(\d{2})")


def mask_phones_in_text(value: str) -> str:
    return PHONE_RE.sub(lambda m: f"+221 {m.group(1)} *** ** {m.group(2)}", value)


def _mask(value: Any) -> Any:
    if isinstance(value, str):
        return mask_phones_in_text(value)
    if isinstance(value, dict):
        return {k: _mask(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_mask(v) for v in value]
    return value


def current_request_id() -> str | None:
    return request_id_var.get()


def mask_phones_processor(_: Any, __: str, event_dict: Any) -> Any:
    return {k: _mask(v) for k, v in event_dict.items()}


def add_request_id(_: Any, __: str, event_dict: Any) -> Any:
    rid = request_id_var.get()
    if rid:
        event_dict.setdefault("request_id", rid)
    return event_dict


def configure_logging() -> None:
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            add_request_id,
            mask_phones_processor,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )


logger = structlog.get_logger("api")

REGISTRY = CollectorRegistry()
HTTP_LATENCY = Histogram(
    "xaalis_http_request_duration_seconds",
    "Latence HTTP par route",
    ["method", "route", "status"],
    registry=REGISTRY,
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.15, 0.25, 0.5, 1, 2.5, 5),
)
HTTP_TOTAL = Counter(
    "xaalis_http_requests_total", "Requêtes HTTP", ["method", "route", "status"], registry=REGISTRY
)


def install_middlewares(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        rid = request.headers.get("x-request-id") or f"req_{uuid.uuid4().hex[:16]}"
        token = request_id_var.set(rid)
        start = time.perf_counter()
        # API4 : taille maximale du corps
        limit = settings.max_body_bytes
        if request.url.path.startswith("/v1/admin/reconciliations"):
            limit = 10 * settings.max_body_bytes
        declared = request.headers.get("content-length")
        response: Response
        raw_query = unquote(request.scope.get("query_string", b"").decode("latin-1"))
        if "\x00" in request.scope.get("path", "") or "\x00" in raw_query:
            response = JSONResponse(
                {
                    "type": "https://api.xaalis.sn/problems/validation-error",
                    "title": "Validation error",
                    "status": 422,
                    "detail": "NUL characters are not allowed",
                    "code": "validation_error",
                },
                status_code=422,
                media_type="application/problem+json",
            )
        elif declared and declared.isdigit() and int(declared) > limit:
            response = JSONResponse(
                {
                    "type": "https://api.xaalis.sn/problems/payload-too-large",
                    "title": "Payload too large",
                    "status": 413,
                    "detail": f"Body exceeds {limit} bytes",
                    "code": "payload_too_large",
                },
                status_code=413,
                media_type="application/problem+json",
            )
        else:
            try:
                response = await call_next(request)
            except Exception:
                logger.exception("unhandled_error", method=request.method, path=request.url.path)
                raise
        duration = time.perf_counter() - start
        route = request.scope.get("route")
        route_path = getattr(route, "path", "unmatched")
        HTTP_LATENCY.labels(request.method, route_path, str(response.status_code)).observe(duration)
        HTTP_TOTAL.labels(request.method, route_path, str(response.status_code)).inc()
        response.headers["X-Request-Id"] = rid
        if route_path not in ("/metrics", "/healthz", "/readyz"):
            logger.info(
                "request",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                duration_ms=round(duration * 1000, 1),
            )
        request_id_var.reset(token)
        return response
