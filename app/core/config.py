from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, model_validator, field_validator
from typing import Literal


class Settings(BaseSettings):
    database_url: str = (
        "mysql+pymysql://silatsense:local-prototype-password@localhost:3306/silatsense"
    )
    # A budget per Engine/process, not a global account/instance limit.
    db_pool_mode: Literal["queue", "null"] = "queue"
    db_pool_size: int = Field(default=1, ge=1)
    db_max_overflow: int = Field(default=0, ge=0)
    db_pool_timeout_seconds: float = Field(default=30, gt=0, le=30)
    db_pool_recycle_seconds: int = Field(default=300, ge=1)
    db_connect_timeout_seconds: int = Field(default=5, ge=1, le=60)
    db_read_timeout_seconds: float = Field(default=10, gt=0, le=120)
    db_write_timeout_seconds: float = Field(default=10, gt=0, le=120)
    jwt_secret: str = "local-only-change-this-secret-before-sharing"
    frontend_origin: str = "http://localhost:3000"
    cookie_secure: bool = False
    mail_adapter: Literal["disabled", "smtp"] = "disabled"
    smtp_host: str = "localhost"
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_from: str = "noreply@localhost"
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_starttls: bool = True
    smtp_timeout_seconds: float = Field(default=10, gt=0, le=30)
    auth_attempts_per_15_minutes: int = Field(default=10, ge=1)
    auth_ip_requests_per_15_minutes: int = Field(default=120, ge=1)
    signup_ip_requests_per_hour: int = Field(default=20, ge=1)
    invitation_member_attempts_per_15_minutes: int = Field(default=10, ge=1)
    invitation_ip_attempts_per_15_minutes: int = Field(default=60, ge=1)
    invitation_creates_per_day: int = Field(default=20, ge=1)
    invitation_max_active: int = Field(default=5, ge=1)
    pose_model_path: str = "artifacts/pose/pose_landmarker_lite.task"
    reference_root: str = "artifacts/reference_profiles"
    analysis_mode: Literal["static", "coach-reference"] = "static"
    upload_analysis_execution: Literal["queued", "inline"] = "queued"
    inline_analysis_timeout_seconds: float = Field(default=240, ge=30, le=240)
    native_library_root: str | None = None
    coach_reference_model_path: str = ".data/models/coach-reference.json"
    coach_reference_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    sample_fps: float = 2
    max_video_mb: int = 100
    max_video_seconds: int = 60
    media_root: str = ".data/media"
    storage_adapter: Literal["local", "b2"] = "local"
    b2_endpoint_url: str = "https://s3.us-west-004.backblazeb2.com"
    b2_region: str = "us-west-004"
    b2_bucket: str = ""
    b2_key_id: str = ""
    b2_application_key: str = Field(default="", repr=False)
    # Required for remote uploads: API and worker must agree on model bytes.
    pose_model_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    media_retention_hours: int = Field(default=24, ge=24, le=24)
    upload_quota_mb: int = Field(default=500, ge=1)
    max_pending_sessions: int = Field(default=2, ge=1)
    upload_reservation_seconds: int = Field(default=300, ge=60)
    video_probe_timeout_seconds: float = Field(default=30, gt=0)
    max_video_dimension: int = Field(default=3840, ge=1)
    max_video_short_dimension: int = Field(default=2160, ge=1)
    process_memory_mb: int = Field(default=2048, ge=128)
    worker_concurrency: int = Field(default=1, ge=1, le=8)
    worker_poll_seconds: float = Field(default=1, gt=0)
    worker_error_backoff_seconds: float = Field(default=5, gt=0)
    worker_error_max_backoff_seconds: float = Field(default=60, gt=0)
    worker_lease_seconds: int = Field(default=60, ge=3)
    worker_heartbeat_seconds: float = Field(default=15, gt=0)
    worker_job_timeout_seconds: float = Field(default=120, gt=0)
    worker_max_attempts: int = Field(default=3, ge=1)
    cleanup_interval_seconds: float = Field(default=60, gt=0)
    cron_secret: str | None = Field(default=None, repr=False)
    cleanup_batch_size: int = Field(default=100, ge=1, le=1000)
    orphan_grace_seconds: int = Field(default=3600, ge=300)
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @field_validator("pose_model_sha256", "coach_reference_sha256", mode="before")
    @classmethod
    def optional_model_checksum(cls, value):
        return None if value == "" else value

    @model_validator(mode="after")
    def heartbeat_before_lease(self):
        if self.worker_heartbeat_seconds >= self.worker_lease_seconds:
            raise ValueError("Worker heartbeat must be shorter than its lease")
        if self.worker_error_max_backoff_seconds < self.worker_error_backoff_seconds:
            raise ValueError("Worker maximum error backoff must cover its initial backoff")
        return self


settings = Settings()
