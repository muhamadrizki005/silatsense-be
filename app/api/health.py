from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from app.core.config import settings
from app.db.session import REQUIRED_SCHEMA_REVISION, get_db
from app.services.storage import get_storage

router = APIRouter(tags=["Operations"])


@router.get("/health/live")
def live():
    return {"status": "ok"}


@router.get("/health/ready")
def ready(db: Session = Depends(get_db)):
    components = {}
    try:
        db.execute(text("SELECT 1"))
        revisions = set(
            db.execute(text("SELECT version_num FROM alembic_version")).scalars()
        )
        components["database"] = (
            "ok" if revisions == {REQUIRED_SCHEMA_REVISION} else "migration_required"
        )
    except Exception:
        components["database"] = "unavailable_or_unmigrated"
    try:
        get_storage().check()
        components["storage"] = "ok"
    except OSError:
        components["storage"] = "unavailable"
    if settings.storage_adapter == "b2":
        components["workerConfiguration"] = (
            "ok" if settings.pose_model_sha256 else "missing_model_checksum"
        )
    if settings.analysis_mode == "coach-reference":
        components["coachReferenceConfiguration"] = (
            "ok" if settings.coach_reference_sha256 else "missing_reference_checksum"
        )
    ok = all(value == "ok" for value in components.values())
    return JSONResponse(
        {"status": "ready" if ok else "not_ready", "components": components},
        status_code=200 if ok else 503,
        headers={"Cache-Control": "no-store"},
    )
