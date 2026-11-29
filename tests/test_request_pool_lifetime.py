"""Concurrent HTTP requests share one connection, even during slow object I/O."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
from threading import Event

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool

from app.core.config import settings
from app.db.session import Base, get_db
from app.main import app
from app.models.entities import MediaAsset, User, now
from app.repositories.training import seed_movements
from helpers import save_completed_evaluation
from test_sessions_jobs import analysis_result
from test_b2_uploads import FakeS3, initiate, put, finish
from app.services.storage import B2Storage


def parallel_reads(pool, client, headers, sid):
    paths = [
        "/api/v1/auth/session",
        "/api/v1/member/dashboard",
        "/api/v1/member/history",
        "/api/v1/member/record-config/pukulan",
        f"/api/v1/member/sessions/{sid}",
    ]
    requests = [pool.submit(client.get, path, headers=headers) for path in paths]
    assert [f.result(timeout=5).status_code for f in requests] == [200] * len(paths)


@pytest.fixture
def single_connection(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_adapter", "b2")
    engine = create_engine(
        "sqlite:///" + str(tmp_path / "pool.db"),
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
        # Assert connection lifetime directly below. Shared CI runners need
        # scheduling headroom for several otherwise independent GET requests.
        pool_timeout=5,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        user = User(
            name="Pool test",
            email="pool@example.com",
            role="MEMBER",
            password_hash="unused",
        )
        db.add(user)
        seed_movements(db)
        db.commit()
        result = save_completed_evaluation(db, user.id, analysis_result())
        sid = result.training_session_id
        db.add(
            MediaAsset(
                session_id=sid,
                user_id=user.id,
                storage_key="objects/pool.mp4",
                mime_type="video/mp4",
                byte_size=4,
                checksum="a" * 64,
                width=64,
                height=64,
                expires_at=now() + timedelta(hours=1),
            )
        )
        db.commit()
        token = jwt.encode(
            {
                "sub": str(user.id),
                "type": "access",
                "authVersion": 0,
                "exp": now().replace(tzinfo=timezone.utc) + timedelta(minutes=5),
            },
            settings.jwt_secret,
            algorithm="HS256",
        )

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, {"Authorization": "Bearer " + token}, sid, engine, factory
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


@pytest.mark.parametrize("operation", ["size", "open_range", "read"])
def test_slow_playback_does_not_starve_other_requests(
    single_connection, monkeypatch, operation
):
    import io
    from app.services import media

    client, headers, sid, engine, _ = single_connection
    entered, release = Event(), Event()

    def wait():
        entered.set()
        assert release.wait(10)

    class Body(io.BytesIO):
        def read(self, count):
            if operation == "read":
                wait()
            return super().read(count)

    class Storage:
        def size(self, key):
            if operation == "size":
                wait()
            return 4

        def open_range(self, key, start, end):
            if operation == "open_range":
                wait()
            return Body(b"abcd")

    monkeypatch.setattr(media, "get_storage", Storage)
    with ThreadPoolExecutor(max_workers=7) as pool:
        video = pool.submit(
            client.get, f"/api/v1/member/sessions/{sid}/video", headers=headers
        )
        try:
            assert entered.wait(5)
            assert engine.pool.checkedout() == 0
            parallel_reads(pool, client, headers, sid)
        finally:
            release.set()
        assert video.result(timeout=5).content == b"abcd"
    assert engine.pool.checkedout() == 0


@pytest.fixture
def object_store(single_connection, monkeypatch):
    from app.services import storage

    monkeypatch.setattr(settings, "pose_model_sha256", "a" * 64)
    monkeypatch.setattr(settings, "upload_analysis_execution", "queued")
    monkeypatch.setattr(settings, "analysis_mode", "static-reference")
    fake = FakeS3()
    adapter = B2Storage(client=fake)
    monkeypatch.setattr(storage, "B2Storage", lambda: adapter)
    return fake, adapter


@pytest.mark.parametrize("operation", ["head_object", "copy_object"])
def test_complete_releases_pool_during_b2(
    single_connection, object_store, monkeypatch, operation
):
    client, headers, sid, engine, _ = single_connection
    fake, _ = object_store
    ticket = initiate(client, headers).json()
    put(fake, ticket)
    original = getattr(fake, operation)
    entered, release = Event(), Event()

    def slow(**kwargs):
        assert engine.pool.checkedout() == 0
        entered.set()
        assert release.wait(10)
        return original(**kwargs)

    monkeypatch.setattr(fake, operation, slow)
    with ThreadPoolExecutor(max_workers=7) as pool:
        complete = pool.submit(finish, client, headers, ticket)
        try:
            assert entered.wait(5)
            parallel_reads(pool, client, headers, sid)
        finally:
            release.set()
        assert complete.result(timeout=5).status_code == 202
    assert engine.pool.checkedout() == 0


def test_overlapping_copies_pin_identical_version(
    single_connection, object_store, monkeypatch
):
    from sqlalchemy import select, func
    from app.models.entities import DirectUpload, AnalysisJob

    client, headers, _, engine, factory = single_connection
    fake, _ = object_store
    ticket = initiate(client, headers).json()
    put(fake, ticket)
    original = fake.copy_object
    entered, release = Event(), Event()
    copied = []

    def slow_first(**kwargs):
        copied.append(kwargs["CopySource"]["VersionId"])
        if len(copied) == 1:
            entered.set()
            assert release.wait(10)
        return original(**kwargs)

    monkeypatch.setattr(fake, "copy_object", slow_first)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(finish, client, headers, ticket)
        try:
            assert entered.wait(5)
            put(fake, ticket, b"X" * len(b"not-yet-validated"))
            second = finish(client, headers, ticket)
            assert second.status_code == 202
        finally:
            release.set()
        assert first.result(timeout=5).json() == second.json()
    with factory() as db:
        row = db.get(DirectUpload, ticket["uploadId"])
        assert db.scalar(select(func.count()).select_from(AnalysisJob)) == 1
        assert len(set(copied)) == 1
        assert fake.objects[f"objects/{row.id}.mp4"][-1]["data"] == b"not-yet-validated"
    assert engine.pool.checkedout() == 0


def test_inline_analysis_does_not_occupy_http_connection(
    single_connection, object_store, monkeypatch
):
    from app.services import inline_analysis
    from app.services.worker import Worker

    client, headers, sid, engine, factory = single_connection
    fake, _ = object_store
    ticket = initiate(client, headers).json()
    put(fake, ticket)
    entered, release = Event(), Event()

    def analyze(worker, claim):
        assert engine.pool.checkedout() == 0
        entered.set()
        assert release.wait(10)
        assert worker.jobs.complete(claim, analysis_result())

    monkeypatch.setattr(settings, "upload_analysis_execution", "inline")
    monkeypatch.setattr(inline_analysis, "SessionLocal", factory)
    monkeypatch.setattr(Worker, "_run", analyze)
    with ThreadPoolExecutor(max_workers=7) as pool:
        complete = pool.submit(finish, client, headers, ticket)
        try:
            assert entered.wait(5)
            parallel_reads(pool, client, headers, sid)
        finally:
            release.set()
        assert complete.result(timeout=5).status_code == 202
    assert engine.pool.checkedout() == 0


@pytest.mark.parametrize("path", ["/api/v1/auth/session", "/api/v1/member/dashboard"])
def test_pool_timeout_logs_safe_stack_and_request_id(
    single_connection, caplog, path, monkeypatch
):
    import json

    client, headers, _, engine, _ = single_connection
    monkeypatch.setattr(engine.pool, "_timeout", 0.05)
    with engine.connect():
        response = client.get(path, headers=headers)
    assert response.status_code == 500
    errors = [
        json.loads(row.message)
        for row in caplog.records
        if row.name == "silatsense.http"
        and '"event": "http_request_failed"' in row.message
    ]
    assert len(errors) == 1
    assert errors[0]["errorCategory"] == "database_pool_timeout"
    requests = [
        json.loads(row.message)
        for row in caplog.records
        if row.name == "silatsense.http" and '"event": "http_request"' in row.message
    ]
    assert errors[0]["requestId"] == requests[-1]["requestId"]
    if path.startswith("/api/v1/member/"):
        assert errors[0]["requestId"] == response.headers["x-request-id"]
    assert errors[0]["stack"][-1]["function"] == "_do_get"
    assert headers["Authorization"].split()[-1] not in caplog.text


def test_failure_logger_omits_error_text_and_sql_values(caplog):
    from sqlalchemy.exc import OperationalError
    from app.core.observability import log_request_failure
    import pymysql

    error = OperationalError(
        "SELECT secret",
        {"password": "private-parameter"},
        pymysql.OperationalError(2013, "private-signed-url"),
    )
    log_request_failure(error, "public-request-id")
    assert '"dbErrorCode": 2013' in caplog.text
    assert '"errorCategory": "database_connection"' in caplog.text
    assert all(
        secret not in caplog.text
        for secret in ("SELECT secret", "private-parameter", "private-signed-url")
    )


def test_retry_failed_copy_keeps_original_object_version(
    single_connection, object_store, monkeypatch
):
    from app.services.storage import StorageUnavailable

    client, headers, _, _, _ = single_connection
    fake, adapter = object_store
    ticket = initiate(client, headers).json()
    put(fake, ticket)
    original = adapter.finalize_version

    def fail(*args):
        raise StorageUnavailable("private-message")

    monkeypatch.setattr(adapter, "finalize_version", fail)
    assert finish(client, headers, ticket).status_code == 503
    put(fake, ticket, b"X" * len(b"not-yet-validated"))
    monkeypatch.setattr(adapter, "finalize_version", original)
    assert finish(client, headers, ticket).status_code == 202
    assert (
        fake.objects[f"objects/{ticket['uploadId']}.mp4"][-1]["data"]
        == b"not-yet-validated"
    )


def test_complete_rechecks_revocation_after_copy(
    single_connection, object_store, monkeypatch
):
    from sqlalchemy import select
    from app.models.entities import DirectUpload, AnalysisJob

    client, headers, _, _, factory = single_connection
    fake, adapter = object_store
    ticket = initiate(client, headers).json()
    put(fake, ticket)
    original = adapter.finalize_version

    def revoke(*args):
        original(*args)
        with factory() as db:
            owner = db.get(User, db.get(DirectUpload, ticket["uploadId"]).user_id)
            owner.auth_version += 1
            db.commit()

    monkeypatch.setattr(adapter, "finalize_version", revoke)
    assert finish(client, headers, ticket).status_code == 401
    with factory() as db:
        assert db.get(DirectUpload, ticket["uploadId"]).session_id is None
        assert db.scalar(select(AnalysisJob)) is None


def test_remote_metadata_never_calls_storage(single_connection, monkeypatch):
    from app.services import sessions

    client, headers, sid, _, _ = single_connection

    def unavailable():
        raise AssertionError("Metadata must not make remote HEAD requests")

    monkeypatch.setattr(sessions, "get_storage", unavailable)
    for path in ("dashboard", "history", f"history/{sid}", f"sessions/{sid}"):
        response = client.get("/api/v1/member/" + path, headers=headers)
        assert response.status_code == 200
