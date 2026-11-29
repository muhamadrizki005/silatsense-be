"""HTTP metadata only: never log request bodies, headers, query strings or raw paths."""

import json
import logging
from pathlib import Path
import traceback
from time import perf_counter
from uuid import uuid4

from app.core.error_metadata import safe_error_metadata

logger = logging.getLogger("silatsense.http")
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)


def log_request_failure(error, request_id):
    # Stack locations only: never exception text, SQL values or local variables.
    logger.error(
        json.dumps(
            dict(
                event="http_request_failed",
                requestId=request_id,
                **safe_error_metadata(error),
                stack=[
                    dict(
                        file=Path(frame.filename).name,
                        line=frame.lineno,
                        function=frame.name,
                    )
                    for frame in traceback.extract_tb(error.__traceback__)
                ],
            )
        )
    )


class RequestLogMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request_id = str(uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        started, status = perf_counter(), 500

        async def send_response(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() != b"x-request-id"
                ]
                headers.append((b"x-request-id", request_id.encode()))
                if scope.get("path", "").startswith("/api/v1/auth/"):
                    headers = [
                        (key, value)
                        for key, value in headers
                        if key.lower() != b"cache-control"
                    ]
                    headers.append((b"cache-control", b"no-store"))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_response)
        except Exception as error:
            # Stack locations only: exception text/locals may contain SQL values,
            # credentials or signed URLs. Correlate with the HTTP request log.
            log_request_failure(error, request_id)
            raise
        finally:
            route = scope.get("route")
            logger.info(
                json.dumps(
                    dict(
                        event="http_request",
                        requestId=request_id,
                        method=scope["method"],
                        route=getattr(route, "path", "unmatched"),
                        status=status,
                        durationMs=round((perf_counter() - started) * 1000, 2),
                    )
                )
            )
