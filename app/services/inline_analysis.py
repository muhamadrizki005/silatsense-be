"""Request-bound processing reuses fenced jobs and releases the HTTP DB session."""

import json
import logging
import time
from uuid import uuid4

from app.core.config import settings
from app.core.error_metadata import safe_error_metadata
from app.db.session import SessionLocal
from app.services.worker import Worker

logger = logging.getLogger(__name__)


def process_session(session_id, factory=None):
    started = time.monotonic()
    worker = Worker(
        factory or SessionLocal,
        "inline-" + uuid4().hex,
        deadline=started + settings.inline_analysis_timeout_seconds,
    )
    try:
        worked = worker.run_once(session_id=int(session_id))
    except Exception as error:
        # A claim/commit outage leaves the committed lease available for recovery.
        # Never log raw DB parameters, credentials, or signed object URLs.
        logger.error(
            json.dumps(
                {"event": "inline_iteration_failed", **safe_error_metadata(error)}
            )
        )
        worked = False
    logger.info(
        json.dumps(
            {
                "event": "inline_request_finished",
                "sessionId": str(session_id),
                "worked": worked,
                "durationMs": round((time.monotonic() - started) * 1000, 2),
            }
        )
    )
