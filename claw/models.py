import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Enum, Float, ForeignKey, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from claw.time_utils import utc_now


class Base(DeclarativeBase):
    pass


def _uuid() -> str:
    return str(uuid.uuid4())


def _now():
    return utc_now()


# ── Enums ─────────────────────────────────────────────────────────────────────


class JobStage(str, enum.Enum):
    discovered = "discovered"
    shortlisted = "shortlisted"
    materials_ready = "materials_ready"
    skipped = "skipped"
    not_scored = "not_scored"
    archived = "archived"


class SubmissionStatus(str, enum.Enum):
    submitted = "submitted"
    waiting_reply = "waiting_reply"
    followup_1_sent = "followup_1_sent"
    followup_2_sent = "followup_2_sent"
    interviewing = "interviewing"
    offer = "offer"
    rejected = "rejected"
    accepted = "accepted"
    declined = "declined"


FOLLOWUP_PENDING_STATUSES = (
    SubmissionStatus.submitted,
    SubmissionStatus.waiting_reply,
    SubmissionStatus.followup_1_sent,
    SubmissionStatus.followup_2_sent,
)


class ActionType(str, enum.Enum):
    shortlist_job = "shortlist_job"
    skip_job = "skip_job"
    restore_job = "restore_job"
    archive_job = "archive_job"
    generate_pack = "generate_pack"
    mark_applied = "mark_applied"
    send_outreach = "send_outreach"
    schedule_follow_up = "schedule_follow_up"
    snooze_job = "snooze_job"
    unsnooze_job = "unsnooze_job"
    reseed_profile = "reseed_profile"


class ParseStatus(str, enum.Enum):
    ok = "ok"
    error = "error"
    pending = "pending"


# ── Tables ────────────────────────────────────────────────────────────────────


class UserProfile(Base):
    __tablename__ = "user_profile"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    name: Mapped[str] = mapped_column(String)
    year: Mapped[str] = mapped_column(String)
    college: Mapped[str] = mapped_column(String)
    preferred_roles: Mapped[list] = mapped_column(JSON, default=list)
    preferred_locations: Mapped[list] = mapped_column(JSON, default=list)
    excluded_roles: Mapped[list] = mapped_column(JSON, default=list)
    skill_keywords: Mapped[list] = mapped_column(JSON, default=list)
    startup_themes: Mapped[list] = mapped_column(JSON, default=list)
    resume_path: Mapped[str] = mapped_column(String, default="resume/master_resume.yaml")
    scraper_config: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=None)


class Job(Base):
    __tablename__ = "job"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    company: Mapped[str] = mapped_column(String)
    title: Mapped[str] = mapped_column(String)
    description: Mapped[str] = mapped_column(Text, default="")
    location: Mapped[str] = mapped_column(String, default="")
    internship_flag: Mapped[bool] = mapped_column(default=False)
    extracted_skills: Mapped[list] = mapped_column(JSON, default=list)

    source: Mapped[str] = mapped_column(String, default="manual_url")
    source_metadata: Mapped[dict] = mapped_column(JSON, default=dict)

    link: Mapped[str] = mapped_column(String)
    canonical_link_hash: Mapped[str] = mapped_column(String, unique=True, index=True)
    dedupe_fingerprint: Mapped[str] = mapped_column(String, index=True)

    posted_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    raw_html: Mapped[str] = mapped_column(Text, default="")
    parse_status: Mapped[str] = mapped_column(Enum(ParseStatus), default=ParseStatus.pending)

    score: Mapped["Score | None"] = relationship(back_populates="job", uselist=False)
    workflow: Mapped["JobWorkflow | None"] = relationship(back_populates="job", uselist=False)
    submission: Mapped["Submission | None"] = relationship(back_populates="job", uselist=False)


class Score(Base):
    __tablename__ = "score"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    job_id: Mapped[str] = mapped_column(ForeignKey("job.id"), unique=True, index=True)
    job: Mapped["Job"] = relationship(back_populates="score")

    skill_match: Mapped[float] = mapped_column(Float, default=0.0)
    preference: Mapped[float] = mapped_column(Float, default=0.0)
    internship_suitability: Mapped[float] = mapped_column(Float, default=0.0)
    ease_of_application: Mapped[float] = mapped_column(Float, default=0.0)
    freshness: Mapped[float] = mapped_column(Float, default=0.0)
    referral_potential: Mapped[float] = mapped_column(Float, default=0.0)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    reasoning: Mapped[str] = mapped_column(Text, default="")


class JobWorkflow(Base):
    __tablename__ = "job_workflow"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    job_id: Mapped[str] = mapped_column(ForeignKey("job.id"), unique=True, index=True)
    job: Mapped["Job"] = relationship(back_populates="workflow")

    stage: Mapped[str] = mapped_column(Enum(JobStage), default=JobStage.discovered, index=True)
    shortlisted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    materials_ready_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_snoozed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    skipped_reason: Mapped[str] = mapped_column(String, default="")
    notes: Mapped[str] = mapped_column(Text, default="")


class Submission(Base):
    __tablename__ = "submission"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    job_id: Mapped[str] = mapped_column(ForeignKey("job.id"), unique=True, index=True)
    job: Mapped["Job"] = relationship(back_populates="submission")

    status: Mapped[str] = mapped_column(
        Enum(SubmissionStatus), default=SubmissionStatus.submitted, index=True
    )
    applied_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    follow_up_due: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_action_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    outreach_sent: Mapped[bool] = mapped_column(default=False)
    tailored_bullets_snapshot: Mapped[list] = mapped_column(JSON, default=list)
    notes: Mapped[str] = mapped_column(Text, default="")


class PendingAction(Base):
    __tablename__ = "pending_action"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    action_type: Mapped[str] = mapped_column(Enum(ActionType), index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    outcome: Mapped[str] = mapped_column(String, default="")


class EventLog(Base):
    __tablename__ = "event_log"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    timestamp: Mapped[datetime] = mapped_column(DateTime, default=_now)
    action: Mapped[str] = mapped_column(String)
    job_id: Mapped[str | None] = mapped_column(String, nullable=True)
    approved_by_user: Mapped[bool] = mapped_column(default=False)
    outcome: Mapped[str] = mapped_column(String, default="")
    details: Mapped[dict] = mapped_column(JSON, default=dict)
