"""Inline completion and recovery use disposable DB/jobs and fake object storage."""

from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import os
import time

import pytest

from sqlalchemy import func, select

from app.core.config import settings
from app.models.entities import AnalysisJob, EvaluationSession, TrainingSession, now
from app.repositories.jobs import JobRepository
from app.services import inline_analysis
from app.services.worker import Worker
from test_b2_uploads import remote, initiate, put, finish  # noqa: F401
from test_sessions_jobs import analysis_result


def test_inline_only_claims_requested_session_and_replays_once(
    client, member, remote, monkeypatch
):
    fake, _, factory = remote
    first = initiate(client, member, key="unrelated").json()
    put(fake, first)
    unrelated = finish(client, member, first).json()
    second = initiate(client, member, key="target").json()
    put(fake, second)
    monkeypatch.setattr(settings, "upload_analysis_execution", "inline")
    monkeypatch.setattr(inline_analysis, "SessionLocal", factory)
    claims = []

    def analyze(worker, claim):
        claims.append(claim)
        assert worker.jobs.complete(claim, analysis_result())

    monkeypatch.setattr(Worker, "_run", analyze)
    accepted = finish(client, member, second)
    assert accepted.status_code == 202
    assert finish(client, member, second).json() == accepted.json()
    assert len(claims) == 1 and claims[0].session_id == int(
        accepted.json()["sessionId"]
    )
    with factory() as db:
        other = db.scalar(
            select(AnalysisJob).where(
                AnalysisJob.session_id == int(unrelated["sessionId"])
            )
        )
        assert other.state == "queued" and other.attempt == 0
        assert db.scalar(select(func.count()).select_from(EvaluationSession)) == 1


def test_retry_after_expired_inline_lease_fences_old_claim(
    client, member, remote, monkeypatch, caplog
):
    fake, _, factory = remote
    ticket = initiate(client, member).json()
    put(fake, ticket)
    monkeypatch.setattr(settings, "upload_analysis_execution", "inline")
    monkeypatch.setattr(inline_analysis, "SessionLocal", factory)
    claimed = []

    def interrupted(worker, claim):
        claimed.append(claim)
        raise RuntimeError("never-log-private-signed-url")

    monkeypatch.setattr(Worker, "_run", interrupted)
    accepted = finish(client, member, ticket).json()
    assert (
        finish(client, member, ticket).json() == accepted
    )  # Active lease suppresses duplicate inference.
    assert len(claimed) == 1
    with factory() as db:
        job = db.get(AnalysisJob, claimed[0].job_id)
        job.lease_until = now() - timedelta(seconds=1)
        db.commit()

    def recovered(worker, claim):
        claimed.append(claim)
        assert worker.jobs.complete(claim, analysis_result())

    monkeypatch.setattr(Worker, "_run", recovered)
    assert finish(client, member, ticket).json() == accepted
    assert len(claimed) == 2
    assert not JobRepository(factory).complete(claimed[0], analysis_result())
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(TrainingSession)) == 1
        assert db.scalar(select(func.count()).select_from(EvaluationSession)) == 1
        assert db.get(AnalysisJob, claimed[0].job_id).attempt == 2
    assert "never-log-private-signed-url" not in caplog.text


def test_inline_expired_request_budget_requeues_without_inference(
    client, member, remote, monkeypatch
):
    fake, _, factory = remote
    ticket = initiate(client, member).json()
    put(fake, ticket)
    accepted = finish(client, member, ticket).json()
    worker = Worker(factory, "deadline-test", deadline=0)
    assert worker.run_once(session_id=int(accepted["sessionId"]))
    with factory() as db:
        job = db.scalar(select(AnalysisJob))
        assert job.state == "queued" and job.attempt == 1
        assert db.scalar(select(EvaluationSession)) is None


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("mysql"),
    reason="Requires disposable MySQL row locks",
)
def test_parallel_inline_confirmations_have_one_claim_and_result(
    client, member, remote, monkeypatch
):
    fake, _, factory = remote
    ticket = initiate(client, member).json()
    put(fake, ticket)
    monkeypatch.setattr(settings, "upload_analysis_execution", "inline")
    monkeypatch.setattr(inline_analysis, "SessionLocal", factory)
    claims = []
    barrier = Barrier(2)

    def analyze(worker, claim):
        claims.append(claim)
        time.sleep(0.1)
        assert worker.jobs.complete(claim, analysis_result())

    def send():
        barrier.wait(timeout=5)
        return finish(client, member, ticket)

    monkeypatch.setattr(Worker, "_run", analyze)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(send) for _ in range(2)]
        replies = [future.result(timeout=30) for future in futures]
    assert all(reply.status_code == 202 for reply in replies)
    assert replies[0].json() == replies[1].json() and len(claims) == 1
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(TrainingSession)) == 1
        assert db.scalar(select(func.count()).select_from(EvaluationSession)) == 1
