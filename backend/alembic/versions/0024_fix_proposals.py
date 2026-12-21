"""Persist generated fixes and isolate candidate model-checking runs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0024_fix_proposals"
down_revision = "0023_auth_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fix_proposals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("source_verification_id", sa.Uuid(), sa.ForeignKey("verifications.id"), nullable=False),
        sa.Column("source_requirement_id", sa.Uuid(), sa.ForeignKey("requirements.id"), nullable=False),
        sa.Column("source_model_version_id", sa.Uuid(), sa.ForeignKey("model_versions.id"), nullable=False),
        sa.Column("source_property_result_id", sa.Uuid(), sa.ForeignKey("property_results.id")),
        sa.Column("property_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("payload", postgresql.JSONB()),
        sa.Column("generation_config", postgresql.JSONB(), nullable=False),
        sa.Column("validation_outcome", postgresql.JSONB()),
        sa.Column("validation_verification_id", sa.Uuid(), sa.ForeignKey("verifications.id")),
        sa.Column("accepted_requirement_id", sa.Uuid(), sa.ForeignKey("requirements.id")),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("requested_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("delivery_seq", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('GENERATING','READY','GENERATION_FAILED','VALIDATING','VALIDATED','ACCEPTED','REJECTED')", name="fix_proposal_status"),
        sa.UniqueConstraint("source_verification_id", "source_model_version_id", "property_id", name="uq_fix_proposals_source_property"),
    )
    op.create_index("ix_fix_proposals_project_created", "fix_proposals", ["project_id", "created_at"])
    op.create_index("ix_fix_proposals_status_deadline", "fix_proposals", ["status", "deadline_at"])
    for table in ("verifications", "model_versions"):
        op.add_column(table, sa.Column("fix_proposal_id", sa.Uuid()))
        op.create_foreign_key(f"fk_{table}_fix_proposal_id", table, "fix_proposals", ["fix_proposal_id"], ["id"])
        op.create_index(f"ix_{table}_fix_proposal_id", table, ["fix_proposal_id"])


def downgrade() -> None:
    for table in ("model_versions", "verifications"):
        op.drop_index(f"ix_{table}_fix_proposal_id", table_name=table)
        op.drop_constraint(f"fk_{table}_fix_proposal_id", table, type_="foreignkey")
        op.drop_column(table, "fix_proposal_id")
    op.drop_index("ix_fix_proposals_status_deadline", table_name="fix_proposals")
    op.drop_index("ix_fix_proposals_project_created", table_name="fix_proposals")
    op.drop_table("fix_proposals")
