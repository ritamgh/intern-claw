"""baseline schema

Revision ID: 001
Revises:
Create Date: 2026-04-23

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_profile",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("year", sa.String, nullable=False),
        sa.Column("college", sa.String, nullable=False),
        sa.Column("preferred_roles", sa.JSON, nullable=False),
        sa.Column("preferred_locations", sa.JSON, nullable=False),
        sa.Column("excluded_roles", sa.JSON, nullable=False),
        sa.Column("skill_keywords", sa.JSON, nullable=False),
        sa.Column("startup_themes", sa.JSON, nullable=False),
        sa.Column("resume_path", sa.String, nullable=False),
    )

    op.create_table(
        "job",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("company", sa.String, nullable=False),
        sa.Column("title", sa.String, nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("location", sa.String, nullable=False),
        sa.Column("internship_flag", sa.Boolean, nullable=False),
        sa.Column("extracted_skills", sa.JSON, nullable=False),
        sa.Column("source", sa.String, nullable=False),
        sa.Column("source_metadata", sa.JSON, nullable=False),
        sa.Column("link", sa.String, nullable=False),
        sa.Column("canonical_link_hash", sa.String, nullable=False, unique=True),
        sa.Column("dedupe_fingerprint", sa.String, nullable=False),
        sa.Column("posted_date", sa.DateTime, nullable=True),
        sa.Column("raw_html", sa.Text, nullable=False),
        sa.Column("parse_status", sa.String, nullable=False),
    )
    op.create_index("ix_job_canonical_link_hash", "job", ["canonical_link_hash"])
    op.create_index("ix_job_dedupe_fingerprint", "job", ["dedupe_fingerprint"])

    op.create_table(
        "score",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("job_id", sa.String, sa.ForeignKey("job.id"), nullable=False, unique=True),
        sa.Column("skill_match", sa.Float, nullable=False),
        sa.Column("preference", sa.Float, nullable=False),
        sa.Column("internship_suitability", sa.Float, nullable=False),
        sa.Column("ease_of_application", sa.Float, nullable=False),
        sa.Column("freshness", sa.Float, nullable=False),
        sa.Column("referral_potential", sa.Float, nullable=False),
        sa.Column("total", sa.Float, nullable=False),
        sa.Column("reasoning", sa.Text, nullable=False),
    )
    op.create_index("ix_score_job_id", "score", ["job_id"])

    op.create_table(
        "job_workflow",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("job_id", sa.String, sa.ForeignKey("job.id"), nullable=False, unique=True),
        sa.Column("stage", sa.String, nullable=False),
        sa.Column("shortlisted_at", sa.DateTime, nullable=True),
        sa.Column("materials_ready_at", sa.DateTime, nullable=True),
        sa.Column("snoozed_until", sa.DateTime, nullable=True),
        sa.Column("last_snoozed_at", sa.DateTime, nullable=True),
        sa.Column("skipped_reason", sa.String, nullable=False),
        sa.Column("notes", sa.Text, nullable=False),
    )
    op.create_index("ix_job_workflow_job_id", "job_workflow", ["job_id"])
    op.create_index("ix_job_workflow_stage", "job_workflow", ["stage"])

    op.create_table(
        "submission",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("job_id", sa.String, sa.ForeignKey("job.id"), nullable=False, unique=True),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("applied_at", sa.DateTime, nullable=False),
        sa.Column("follow_up_due", sa.DateTime, nullable=True),
        sa.Column("last_action_at", sa.DateTime, nullable=False),
        sa.Column("outreach_sent", sa.Boolean, nullable=False),
        sa.Column("tailored_bullets_snapshot", sa.JSON, nullable=False),
        sa.Column("notes", sa.Text, nullable=False),
    )
    op.create_index("ix_submission_job_id", "submission", ["job_id"])
    op.create_index("ix_submission_status", "submission", ["status"])

    op.create_table(
        "pending_action",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("action_type", sa.String, nullable=False),
        sa.Column("payload", sa.JSON, nullable=False),
        sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("resolved_at", sa.DateTime, nullable=True),
        sa.Column("outcome", sa.String, nullable=False),
    )
    op.create_index("ix_pending_action_action_type", "pending_action", ["action_type"])

    op.create_table(
        "event_log",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("timestamp", sa.DateTime, nullable=False),
        sa.Column("action", sa.String, nullable=False),
        sa.Column("job_id", sa.String, nullable=True),
        sa.Column("approved_by_user", sa.Boolean, nullable=False),
        sa.Column("outcome", sa.String, nullable=False),
        sa.Column("details", sa.JSON, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("event_log")
    op.drop_table("pending_action")
    op.drop_table("submission")
    op.drop_table("job_workflow")
    op.drop_table("score")
    op.drop_table("job")
    op.drop_table("user_profile")
