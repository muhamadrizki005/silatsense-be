from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import os
from pathlib import Path
from threading import Barrier

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.main import app
from app.models.entities import AnalysisJob, DirectUpload, UploadReservation, now
from app.services.cleanup import cleanup_once
from test_b2_uploads import remote, initiate, request_body, put, finish  # noqa: F401
from test_mysql_sessions import concurrent_uploads, request_upload  # noqa: F401


def expire(factory, ticket, *, both=True):
    with factory() as db:
        db.get(UploadReservation, ticket["uploadId"]).expires_at = now() - timedelta(
            seconds=1
        )
        if both:
            db.get(DirectUpload, ticket["uploadId"]).expires_at = now() - timedelta(
                seconds=1
            )
        db.commit()


def test_expired_bytes_do_not_block_active_byte_quota(
    client, member, remote, monkeypatch
):
    _, _, factory = remote
    monkeypatch.setattr(settings, "upload_quota_mb", 1)
    body = request_body(b"x" * (700 * 1024))
    ticket = initiate(client, member, body).json()
    expire(factory, ticket)
    assert initiate(client, member, body, "new").status_code == 201
    result = initiate(client, member, body, "over-byte-limit")
    assert result.status_code == 429 and result.json()["code"] == "quota_exceeded"


def test_scoped_cleanup_keeps_active_reservations_and_idempotency(
    client, member, remote
):
    _, _, factory = remote
    expired = initiate(client, member).json()
    active = initiate(client, member, key="active").json()
    expire(factory, expired)
    cleanup_once(
        factory,
        reservation_ids=[expired["uploadId"], active["uploadId"]],
        reservations_only=True,
    )
    with factory() as db:
        assert db.get(UploadReservation, expired["uploadId"]) is None
        assert db.get(UploadReservation, active["uploadId"]) is not None
        assert db.get(DirectUpload, expired["uploadId"]) is not None
    assert initiate(client, member).status_code == 410
    assert (
        initiate(client, member, key="active").json()["uploadId"] == active["uploadId"]
    )


def test_expiry_during_copy_never_creates_job(client, member, remote, monkeypatch):
    fake, adapter, factory = remote
    ticket = initiate(client, member).json()
    put(fake, ticket)
    original = adapter.finalize_version

    def copy_then_expire(*args):
        original(*args)
        expire(factory, ticket, both=False)

    monkeypatch.setattr(adapter, "finalize_version", copy_then_expire)
    assert finish(client, member, ticket).status_code == 410
    with factory() as db:
        assert db.scalar(select(AnalysisJob)) is None


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("mysql"),
    reason="MySQL row locks required",
)
@pytest.mark.parametrize("quota", ["count", "bytes"])
def test_concurrent_new_uploads_with_expired_reservations(
    client, member, remote, monkeypatch, quota
):
    _, _, factory = remote
    old = initiate(client, member).json()
    expire(factory, old)
    body = request_body()
    if quota == "count":
        monkeypatch.setattr(settings, "max_pending_sessions", 1)
    else:
        monkeypatch.setattr(settings, "upload_quota_mb", 1)
        body = request_body(b"x" * (700 * 1024))
    barrier = Barrier(2)

    def create(key):
        with TestClient(app) as other:
            barrier.wait(timeout=10)
            return initiate(other, member, body, key=key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(create, key) for key in ("a", "b")]
        responses = [future.result(timeout=30) for future in futures]
    assert sorted(r.status_code for r in responses) == [201, 429]
    with factory() as db:
        assert (
            len(
                db.scalars(
                    select(UploadReservation).where(
                        UploadReservation.expires_at > now()
                    )
                ).all()
            )
            == 1
        )


def test_cleanup_scheduler_secret_and_batch(client, monkeypatch):
    from app.api import maintenance

    monkeypatch.setattr(settings, "cron_secret", None)
    assert client.get("/internal/cleanup").status_code == 503
    monkeypatch.setattr(settings, "cron_secret", "test-only-strong-cron-secret")
    called = []
    monkeypatch.setattr(
        maintenance,
        "cleanup_once",
        lambda factory, **kwargs: called.append(kwargs) or 2,
    )
    assert client.get("/internal/cleanup").status_code == 401
    assert not called
    result = client.get(
        "/internal/cleanup",
        headers={"Authorization": "Bearer test-only-strong-cron-secret"},
    )
    assert result.status_code == 200 and result.json()["deletedMediaAndOrphans"] == 2
    assert called[0]["deadline"] > 0

    def storage_failure(factory, **kwargs):
        kwargs["stats"].update(storageFailures=1, deadlineReached=False)
        return 0

    monkeypatch.setattr(maintenance, "cleanup_once", storage_failure)
    result = client.get(
        "/internal/cleanup",
        headers={"Authorization": "Bearer test-only-strong-cron-secret"},
    )
    assert result.status_code == 503 and result.json()["status"] == "partial"
    assert "/internal/cleanup" not in app.openapi()["paths"]
    config = json.loads(Path("vercel.json").read_text())
    assert config["crons"] == [{"path": "/internal/cleanup", "schedule": "0 20 * * *"}]


def test_local_upload_ignores_expired_count_and_bytes(
    client, member, concurrent_uploads, monkeypatch
):
    video, factory = concurrent_uploads
    monkeypatch.setattr(settings, "max_pending_sessions", 1)
    monkeypatch.setattr(settings, "upload_quota_mb", 1)
    with factory() as db:
        from app.models.entities import User

        owner = db.scalar(select(User.id).where(User.email == "one@example.com"))
        db.add(
            UploadReservation(
                id="f" * 32,
                user_id=owner,
                storage_key="objects/" + "f" * 32 + ".mp4",
                reserved_bytes=2 * 1024 * 1024,
                expires_at=now() - timedelta(seconds=1),
            )
        )
        db.commit()
    result = request_upload(member, video, "local-after-expiry")
    assert result.status_code == 202, result.text
    with factory() as db:
        assert db.get(UploadReservation, "f" * 32) is not None


def test_cleanup_rechecks_expiry_after_owner_lock(client, member, remote, monkeypatch):
    from app.services import cleanup as cleanup_module

    _, _, factory = remote
    ticket = initiate(client, member).json()
    expire(factory, ticket)
    original = cleanup_module.lock_user

    def renewed_before_lock(db, owner):
        with factory() as renewal:
            renewal.get(UploadReservation, ticket["uploadId"]).expires_at = (
                now() + timedelta(minutes=5)
            )
            renewal.commit()
        return original(db, owner)

    monkeypatch.setattr(cleanup_module, "lock_user", renewed_before_lock)
    stats = {}
    cleanup_once(
        factory,
        reservation_ids=[ticket["uploadId"]],
        reservations_only=True,
        stats=stats,
    )
    assert stats["reservationsDeleted"] == 0
    with factory() as db:
        assert db.get(UploadReservation, ticket["uploadId"]).expires_at > now()


def test_scoped_cleanup_never_scans_media_or_orphans(
    client, member, remote, monkeypatch
):
    _, adapter, factory = remote
    monkeypatch.setattr(
        adapter, "candidates", lambda: pytest.fail("Scoped cleanup scanned objects")
    )
    assert cleanup_once(factory, reservation_ids=[], reservations_only=True) == 0
    with pytest.raises(ValueError):
        cleanup_once(factory, reservation_ids=[])


def test_cleanup_deadline_leaves_expired_reservation_retryable(client, member, remote):
    _, _, factory = remote
    ticket = initiate(client, member).json()
    expire(factory, ticket)
    stats = {}
    assert cleanup_once(factory, deadline=0, stats=stats) == 0
    assert stats["deadlineReached"] and stats["reservationsDeleted"] == 0
    with factory() as db:
        assert db.get(UploadReservation, ticket["uploadId"]) is not None
