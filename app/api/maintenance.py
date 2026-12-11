"""Private scheduler hook; deliberately excluded from the public API contract."""

import secrets
import time
import logging
import json

from fastapi import APIRouter, Header, HTTPException
from starlette.responses import JSONResponse

from app.core.config import settings
from app.db.session import SessionLocal
from app.services.cleanup import cleanup_once

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/internal/cleanup", include_in_schema=False)
def cleanup(authorization: str = Header(default="")):
    expected = settings.cron_secret
    if not expected or len(expected) < 16:
        raise HTTPException(503, detail="cleanup_not_configured")
    if not secrets.compare_digest(
        authorization.encode(), f"Bearer {expected}".encode()
    ):
        raise HTTPException(401, detail="unauthorized")
    # Leave headroom inside the 300-second function limit. Retries are safe.
    stats = {}
    deleted = cleanup_once(SessionLocal, deadline=time.monotonic() + 200, stats=stats)
    partial = stats.get("storageFailures", 0) > 0 or stats.get("deadlineReached", False)
    result = {
        "status": "partial" if partial else "batch_completed",
        "deletedMediaAndOrphans": deleted,
        **stats,
    }
    logger.info("cleanup_batch_result %s", json.dumps(result))
    return JSONResponse(
        result,
        status_code=503 if stats.get("storageFailures", 0) else 200,
        headers={"Cache-Control": "no-store"},
    )
